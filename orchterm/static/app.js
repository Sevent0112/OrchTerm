/* OrchTerm Web 工作台 */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const S = {
  data: null,
  version: -1,
  selectedId: null,
  tab: 'agents',
  statusFilter: null,
  agentFilter: '',
  groupFilter: '',
  query: '',
  sort: { field: 'last_activity', desc: true },
  history: [],
  commands: [],
  historyFor: null,
  ctxItems: [],
  ctxIndex: -1,
  modal: null,
  term: { id: null, name: '', timer: null, polling: false, lastEsc: 0, fitTimer: null },
  loading: false,
};

const STATUS_META = {
  running: { label: '运行中', cls: 'status-running', color: '#16a34a' },
  waiting: { label: '等待输入', cls: 'status-waiting', color: '#e0962a' },
  completed: { label: '已完成', cls: 'status-completed', color: '#9aa1ad' },
  error: { label: '异常', cls: 'status-error', color: '#d92d2d' },
};

function esc(v) {
  return String(v == null ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function fmtClock(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  if (sameDay) return `${hh}:${mm}`;
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${hh}:${mm}`;
}

function fmtClockSec(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  const ss = String(d.getSeconds()).padStart(2, '0');
  return `${hh}:${mm}:${ss}`;
}

function fmtRel(ts) {
  if (!ts) return '—';
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 5) return '刚刚';
  if (s < 60) return `${s} 秒前`;
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`;
  return `${Math.floor(s / 86400)} 天前`;
}

function agentKey(type) {
  const t = (type || '').toLowerCase();
  if (t.includes('claude')) return 'claude';
  if (t.includes('codex')) return 'codex';
  if (t.includes('copilot')) return 'copilot';
  if (t.includes('opencode')) return 'opencode';
  return 'unknown';
}

function agentBadge(type) {
  const key = agentKey(type);
  const letter = { claude: 'C', codex: 'X', copilot: 'G', opencode: 'O', unknown: '?' }[key];
  return `<span class="agent-badge agent-${key}">${letter}</span>`;
}

function statusPill(status) {
  const m = STATUS_META[status] || STATUS_META.completed;
  return `<span class="status-pill ${m.cls}"><span class="dot"></span>${esc(m.label)}</span>`;
}

/* ---------- API ---------- */

async function loadState() {
  if (S.loading) return;
  S.loading = true;
  try {
    const r = await fetch('/api/state', { cache: 'no-store' });
    const d = await r.json();
    S.version = d.version;
    S.data = d;
    ensureSelection();
    render();
  } catch (e) {
    /* 服务暂不可用，等待 SSE 重连或轮询 */
  } finally {
    S.loading = false;
  }
}

async function act(method, path, body) {
  try {
    const r = await fetch(path, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    let d;
    try { d = await r.json(); } catch { d = { ok: r.ok, message: r.statusText }; }
    if (d.ok === false) {
      toast(d.message || '操作失败', true);
    } else if (d.message) {
      toast(d.message);
    }
    await loadState();
    return d;
  } catch (e) {
    toast('请求失败：' + e.message, true);
    return { ok: false, message: e.message };
  }
}

function toast(message, isError = false) {
  const root = $('#toast-root');
  const el = document.createElement('div');
  el.className = 'toast' + (isError ? ' error' : '');
  el.textContent = message;
  root.appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity .25s'; }, 3200);
  setTimeout(() => el.remove(), 3600);
}

/* ---------- derived data ---------- */

function sessions() { return (S.data && S.data.sessions) || []; }
function terminals() { return (S.data && S.data.terminals) || []; }

function visibleSessions() {
  const q = S.query.trim().toLowerCase();
  const out = sessions().filter((s) => {
    if (S.statusFilter && s.status !== S.statusFilter) return false;
    if (S.agentFilter && s.agent_type !== S.agentFilter) return false;
    if (S.groupFilter && s.group !== S.groupFilter) return false;
    if (q) {
      const hay = `${s.label} ${s.cwd} ${s.agent_type} ${s.location} ${s.terminal_name}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  const order = { running: 0, waiting: 1, completed: 2, error: 3 };
  const keyf = {
    last_activity: (s) => s.last_activity,
    status: (s) => order[s.status] ?? 9,
    agent: (s) => (s.agent_type || '').toLowerCase(),
    cwd: (s) => (s.cwd || '').toLowerCase(),
    location: (s) => (s.location || '').toLowerCase(),
    source: (s) => (s.reported ? 1 : 0),
  }[S.sort.field] || ((s) => s.last_activity);
  out.sort((a, b) => {
    const ka = keyf(a), kb = keyf(b);
    let cmp = ka < kb ? -1 : ka > kb ? 1 : 0;
    return S.sort.desc ? -cmp : cmp;
  });
  return out;
}

function ensureSelection() {
  const vis = visibleSessions();
  if (S.selectedId && vis.some((s) => s.id === S.selectedId)) return;
  S.selectedId = vis.length ? vis[0].id : null;
  if (S.selectedId !== S.historyFor) loadHistory(S.selectedId);
}

function selectedSession() {
  return sessions().find((s) => s.id === S.selectedId) || null;
}

async function loadHistory(id) {
  S.historyFor = id;
  S.history = [];
  S.commands = [];
  if (!id) return;
  try {
    const [r, c] = await Promise.all([
      fetch(`/api/sessions/${encodeURIComponent(id)}/history`),
      fetch(`/api/sessions/${encodeURIComponent(id)}/commands`),
    ]);
    if (S.historyFor !== id) return;
    S.history = await r.json();
    S.commands = await c.json();
    renderDetail();
  } catch (e) { /* ignore */ }
}

/* ---------- render ---------- */

function render() {
  renderSummary();
  renderFilters();
  renderList();
  renderDetail();
  if (S.term.id) updateTerminalAgent();
}

function renderSummary() {
  const all = sessions();
  const counts = { all: all.length, running: 0, waiting: 0, completed: 0, error: 0 };
  all.forEach((s) => { if (counts[s.status] !== undefined) counts[s.status] += 1; });
  const items = [
    { key: null, label: '全部', color: '#8d94a1', count: counts.all },
    { key: 'running', label: '运行中', color: '#16a34a', count: counts.running },
    { key: 'waiting', label: '等待输入', color: '#e0962a', count: counts.waiting, extra: 'waiting' },
    { key: 'completed', label: '已完成', color: '#9aa1ad', count: counts.completed },
    { key: 'error', label: '异常', color: '#d92d2d', count: counts.error },
  ];
  $('#summary').innerHTML = items.map((it) => {
    const active = S.statusFilter === it.key;
    const cls = ['chip', active ? 'active' : '', it.extra || '', (it.extra && it.count > 0) ? 'has-items' : ''].join(' ');
    return `<button class="${cls}" data-status="${it.key || 'all'}">
      <span class="dot" style="background:${it.color}"></span>${it.label}
      <span class="count">${it.count}</span></button>`;
  }).join('');
}

function renderFilters() {
  const agentSel = $('#filter-agent');
  const types = Array.from(new Set(sessions().map((s) => s.agent_type))).sort();
  const curAgent = S.agentFilter;
  agentSel.innerHTML = '<option value="">全部类型</option>' +
    types.map((t) => `<option value="${esc(t)}" ${t === curAgent ? 'selected' : ''}>${esc(t)}</option>`).join('');
  if (types.includes(curAgent) === false) { S.agentFilter = ''; agentSel.value = ''; }

  const groupSel = $('#filter-group');
  const groups = (S.data && S.data.groups) || [];
  const curGroup = S.groupFilter;
  groupSel.innerHTML = '<option value="">全部任务组</option>' +
    groups.map((g) => `<option value="${esc(g)}" ${g === curGroup ? 'selected' : ''}>${esc(g)}</option>`).join('');
  if (groups.includes(curGroup) === false) { S.groupFilter = ''; groupSel.value = ''; }

  const search = $('#search');
  if (document.activeElement !== search && search.value !== S.query) search.value = S.query;
}

function renderList() {
  $('#agents-view').hidden = S.tab !== 'agents';
  $('#terminals-view').hidden = S.tab !== 'terminals';
  $$('.tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === S.tab));
  if (S.tab === 'agents') renderAgentList(); else renderTerminalList();
}

function renderAgentList() {
  const head = $('#list-head');
  $$('.sortable', head).forEach((el) => {
    const active = el.dataset.sort === S.sort.field;
    el.classList.toggle('active', active);
    const base = { status: '状态', agent: 'Agent 类型', cwd: '标签 / 工作目录', location: '终端位置', last_activity: '最后活动', source: '来源' }[el.dataset.sort];
    el.textContent = base + (active ? (S.sort.desc ? ' ↓' : ' ↑') : '');
  });

  const vis = visibleSessions();
  const list = $('#session-list');
  if (!vis.length) {
    const hasAny = sessions().length > 0;
    list.innerHTML = `<div class="empty-state">
      <div class="empty-icon"><svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="14" rx="2"/><path d="m7 9 3 2-3 2M12 13h5"/></svg></div>
      <div class="empty-title">${hasAny ? '没有符合筛选条件的会话' : '还没有发现 Agent 会话'}</div>
      <div class="empty-sub">${hasAny ? '试试清除筛选条件，或按 Esc。' : '点击「＋ 新建终端」启动一个托管终端，然后在其中运行 Claude Code、Codex 等 Agent。'}</div>
    </div>`;
    return;
  }
  const scroll = list.scrollTop;
  list.innerHTML = vis.map((s) => {
    const waiting = s.status === 'waiting' ? ' waiting' : '';
    const selected = s.id === S.selectedId ? ' selected' : '';
    const loc = s.terminal_name ? `终端 ${s.terminal_name}` : (s.location || '—');
    const tip = [
      `${s.display_name} · ${s.agent_type}`,
      `状态：${s.status_label}（${s.source_label}）`,
      `目录：${s.cwd}`,
      `位置：${s.location}`,
      `启动：${fmtClockSec(s.started_at)}  最后活动：${fmtClockSec(s.last_activity)}`,
      s.group ? `任务组：${s.group}` : '',
      s.ignored ? '已忽略提醒' : '',
      s.detail ? `备注：${s.detail}` : '',
    ].filter(Boolean).join('\n');
    return `<div class="row${waiting}${selected}" data-id="${esc(s.id)}" tabindex="0" title="${esc(tip)}">
      <div class="col col-status">${statusPill(s.status)}</div>
      <div class="col col-agent"><span class="agent-cell">${agentBadge(s.agent_type)}<span>${esc(s.agent_type)}</span></span></div>
      <div class="col col-name"><div class="cell-main">
        <div class="cell-name">${esc(s.display_name)}${s.group ? ` <span class="src-tag">${esc(s.group)}</span>` : ''}</div>
        <div class="cell-path">${esc(s.cwd)}</div>
      </div></div>
      <div class="col col-loc"><span class="loc-chip">${esc(loc)}</span></div>
      <div class="col col-time"><span class="time-cell" title="${fmtClockSec(s.last_activity)}">${fmtRel(s.last_activity)}</span></div>
      <div class="col col-src"><span class="src-tag ${s.reported ? 'reported' : ''}">${esc(s.source_label)}</span></div>
    </div>`;
  }).join('');
  list.scrollTop = scroll;
}

function renderTerminalList() {
  const list = $('#terminal-list');
  const terms = terminals();
  if (!terms.length) {
    list.innerHTML = `<div class="empty-state">
      <div class="empty-icon"><svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="14" rx="2"/><path d="m7 9 3 2-3 2M12 13h5"/></svg></div>
      <div class="empty-title">还没有托管终端</div>
      <div class="empty-sub">点击右上角「＋ 新建终端」创建一个，终端会在服务端持续运行，随时可以重新打开。</div>
    </div>`;
    return;
  }
  list.innerHTML = terms.map((t) => `<div class="term-row" data-term="${esc(t.id)}">
    <div class="term-name"><span class="term-glyph">&gt;_</span>${esc(t.name)}</div>
    <div><span class="status-pill status-running"><span class="dot"></span>运行中</span></div>
    <div class="term-cwd" title="${esc(t.cwd)}">${esc(t.cwd)}</div>
    <div class="time-cell">${fmtClock(t.created_at)}</div>
    <div class="term-actions">
      <button class="mini-btn" data-term-open="${esc(t.id)}">打开</button>
      <button class="mini-btn danger" data-term-kill="${esc(t.id)}">终止</button>
    </div>
  </div>`).join('');
}

function renderDetail() {
  const panel = $('#detail');
  const s = selectedSession();
  if (!s) {
    panel.innerHTML = '<div class="detail-empty">选择一个会话查看详情与可用操作</div>';
    return;
  }
  const canOpenTerm = !!s.term_id;
  const hist = (S.historyFor === s.id ? S.history : []).slice(0, 8);
  const cmds = (S.historyFor === s.id ? S.commands : []).slice(0, 5);
  const cmdHtml = cmds.length ? cmds.map((c) => `<div class="tl-item">
      <span class="tl-time">${fmtClockSec(c.ts)}</span>
      <span class="tl-label" style="font-family:var(--mono);font-size:12px;word-break:break-all">${esc(c.command)}</span>
      <span class="tl-src">${c.ok ? '' : '失败'}</span>
    </div>`).join('') : '';
  const histHtml = hist.length ? hist.map((h) => {
    const m = STATUS_META[h.status] || STATUS_META.completed;
    return `<div class="tl-item">
      <span class="tl-time">${fmtClockSec(h.ts)}</span>
      <span class="tl-dot" style="background:${m.color}"></span>
      <span class="tl-label">${esc(m.label)}</span>
      <span class="tl-src">${h.source === 'reported' ? '上报' : '推断'}</span>
    </div>`;
  }).join('') : '<div class="detail-empty" style="padding:8px 0">暂无状态变化记录</div>';

  panel.innerHTML = `
    <div class="detail-head">
      <div class="detail-title-row">${statusPill(s.status)}<span class="src-tag ${s.reported ? 'reported' : ''}">${esc(s.source_label)}</span></div>
      <div class="detail-title">${esc(s.display_name)}</div>
      <div class="detail-sub">${esc(s.cwd)}</div>
    </div>
    <div class="detail-section">
      <div class="action-grid">
        <button class="action-btn primary wide" data-action="open" ${canOpenTerm ? '' : 'disabled style="opacity:.5;cursor:not-allowed"'}>${canOpenTerm ? '打开终端' : '打开终端（仅托管终端可用）'}</button>
        <button class="action-btn" data-action="send">发送指令</button>
        <button class="action-btn" data-action="interrupt">中断</button>
        <button class="action-btn" data-action="rename">重命名</button>
        <button class="action-btn danger" data-action="terminate">终止会话</button>
        <button class="action-btn" data-action="group">任务组</button>
        <button class="action-btn" data-action="ignore">${s.ignored ? '恢复提醒' : '忽略提醒'}</button>
      </div>
    </div>
    <div class="detail-section">
      <div class="section-title">会话信息</div>
      <dl class="meta-grid">
        <dt>Agent</dt><dd>${esc(s.agent_type)}</dd>
        <dt>位置</dt><dd class="mono">${esc(s.location || '—')}</dd>
        <dt>进程</dt><dd class="mono">PID ${s.pid ?? '—'}${s.pgid ? ` · PGID ${s.pgid}` : ''}</dd>
        <dt>启动</dt><dd>${fmtClockSec(s.started_at)}</dd>
        <dt>最后活动</dt><dd>${fmtRel(s.last_activity)} <span style="color:var(--text-3)">(${fmtClockSec(s.last_activity)})</span></dd>
        <dt>任务组</dt><dd>${s.group ? esc(s.group) : '<span style="color:var(--text-3)">无</span>'}</dd>
        <dt>提醒</dt><dd>${s.ignored ? '已忽略' : '开启'}</dd>
        ${s.detail ? `<dt>备注</dt><dd>${esc(s.detail)}</dd>` : ''}
      </dl>
    </div>
    ${cmdHtml ? `<div class="detail-section"><div class="section-title">最近指令</div><div class="timeline">${cmdHtml}</div></div>` : ''}
    <div class="detail-section">
      <div class="section-title">状态历史</div>
      <div class="timeline">${histHtml}</div>
    </div>`;
}

/* ---------- context menu ---------- */

function showContextMenu(x, y, items) {
  const menu = $('#context-menu');
  S.ctxItems = items;
  S.ctxIndex = -1;
  menu.innerHTML = items.map((it, i) => it.sep
    ? '<div class="ctx-sep"></div>'
    : `<div class="ctx-item ${it.danger ? 'danger' : ''}" data-idx="${i}">
        <span>${esc(it.label)}</span>${it.key ? `<span class="key">${esc(it.key)}</span>` : ''}</div>`).join('');
  menu.hidden = false;
  const rect = menu.getBoundingClientRect();
  const px = Math.max(8, Math.min(x, window.innerWidth - rect.width - 8));
  const py = Math.max(8, Math.min(y, window.innerHeight - rect.height - 8));
  menu.style.left = px + 'px';
  menu.style.top = py + 'px';
}

function hideContextMenu() {
  $('#context-menu').hidden = true;
  S.ctxItems = [];
  S.ctxIndex = -1;
}

function runContextItem(idx) {
  const it = S.ctxItems[idx];
  hideContextMenu();
  if (it && it.action) it.action();
}

function moveContext(delta) {
  const idxs = S.ctxItems.map((it, i) => (it.sep ? -1 : i)).filter((i) => i >= 0);
  if (!idxs.length) return;
  let pos = idxs.indexOf(S.ctxIndex);
  pos = (pos + delta + idxs.length) % idxs.length;
  S.ctxIndex = idxs[pos];
  $$('.ctx-item', $('#context-menu')).forEach((el) => {
    el.classList.toggle('active', Number(el.dataset.idx) === S.ctxIndex);
  });
}

function sessionContextItems(s) {
  return [
    { label: '打开终端', key: '⏎', action: () => openSessionTerminal(s) },
    { label: '发送指令', key: 's', action: () => modalSend(s) },
    { label: '中断', key: 'i', action: () => confirmInterrupt(s) },
    { sep: true },
    { label: '重命名', key: 'r', action: () => modalRename(s) },
    { label: '加入任务组', key: 'g', action: () => modalGroup(s) },
    { label: s.ignored ? '恢复提醒' : '忽略提醒', key: 'm', action: () => act('POST', `/api/sessions/${encodeURIComponent(s.id)}/ignore`, { ignored: !s.ignored }) },
    { sep: true },
    { label: '终止会话', key: 'x', danger: true, action: () => confirmTerminate(s) },
  ];
}

/* ---------- modal framework ---------- */

function openModal({ title, bodyHtml, buttons = [], wide = false }) {
  const root = $('#modal-root');
  $('#modal-title').textContent = title;
  $('#modal-body').innerHTML = bodyHtml;
  $('.modal', root).classList.toggle('wide', wide);
  const foot = $('#modal-foot');
  foot.innerHTML = '';
  buttons.forEach((b) => {
    const el = document.createElement('button');
    el.className = b.cls || 'secondary-btn';
    el.textContent = b.label;
    if (b.id) el.id = b.id;
    el.addEventListener('click', () => b.onClick && b.onClick());
    foot.appendChild(el);
  });
  root.hidden = false;
  S.modal = { buttons };
  const focusable = $('input, textarea, select', $('#modal-body'));
  if (focusable) setTimeout(() => focusable.focus(), 30);
}

function closeModal() {
  $('#modal-root').hidden = true;
  S.modal = null;
}

function modalConfirm({ title, message, confirmLabel = '确认', danger = false }) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (done) return; done = true; closeModal(); resolve(v); };
    openModal({
      title,
      bodyHtml: `<p style="margin:4px 0 2px;white-space:pre-line">${esc(message)}</p>`,
      buttons: [
        { label: '取消 (Esc)', onClick: () => finish(false) },
        { label: confirmLabel, cls: 'primary-btn' + (danger ? ' danger-btn' : ''), onClick: () => finish(true) },
      ],
    });
    S.modal.onEscape = () => finish(false);
  });
}

function modalPrompt({ title, label, initial = '', placeholder = '', confirmLabel = '确定' }) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (done) return; done = true; closeModal(); resolve(v); };
    openModal({
      title,
      bodyHtml: `<label>${esc(label)}</label><input type="text" id="prompt-input" value="${esc(initial)}" placeholder="${esc(placeholder)}" autocomplete="off">`,
      buttons: [
        { label: '取消 (Esc)', onClick: () => finish(null) },
        { label: confirmLabel, cls: 'primary-btn', onClick: () => finish($('#prompt-input').value) },
      ],
    });
    const input = $('#prompt-input');
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); finish(input.value); } });
    S.modal.onEscape = () => finish(null);
  });
}

/* ---------- session actions ---------- */

function openSessionTerminal(s) {
  if (s.term_id) {
    openTerminal(s.term_id, s.terminal_name);
  } else {
    toast('该会话运行在 OrchTerm 之外的终端，无法直接打开；请在原终端操作，或使用中断 / 终止。', true);
  }
}

async function modalSend(s) {
  openModal({
    title: `向「${s.display_name}」发送指令`,
    bodyHtml: `<label>指令内容（发送后会附加回车）</label>
      <textarea id="send-text" placeholder="例如：继续执行下一步"></textarea>`,
    buttons: [
      { label: '取消 (Esc)', onClick: closeModal },
      { label: '发送 (Ctrl+Enter)', cls: 'primary-btn', id: 'send-confirm', onClick: submitSend },
    ],
  });
  const ta = $('#send-text');
  ta.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); submitSend(); }
  });
  async function submitSend() {
    const text = ta.value.trim();
    if (!text) { toast('指令不能为空', true); return; }
    closeModal();
    await act('POST', `/api/sessions/${encodeURIComponent(s.id)}/send`, { text });
  }
}

async function confirmInterrupt(s) {
  const ok = await modalConfirm({
    title: '中断会话',
    message: `向「${s.display_name}」发送中断信号（Ctrl-C）？`,
    confirmLabel: '中断',
  });
  if (ok) await act('POST', `/api/sessions/${encodeURIComponent(s.id)}/interrupt`);
}

async function confirmTerminate(s) {
  const ok = await modalConfirm({
    title: '终止会话',
    message: `终止「${s.display_name}」（${s.agent_type}，PID ${s.pid}）？\n该操作会结束 Agent 进程，不可恢复。`,
    confirmLabel: '确认终止',
    danger: true,
  });
  if (ok) await act('POST', `/api/sessions/${encodeURIComponent(s.id)}/terminate`);
}

async function modalRename(s) {
  const label = await modalPrompt({
    title: `重命名「${s.display_name}」`,
    label: '自定义标签（仅 OrchTerm 内部使用）',
    initial: s.label || '',
    placeholder: '例如：builder',
    confirmLabel: '保存',
  });
  if (label !== null) await act('POST', `/api/sessions/${encodeURIComponent(s.id)}/rename`, { label });
}

function modalGroup(s) {
  const groups = (S.data && S.data.groups) || [];
  const rows = groups.map((g) => `<div class="kv-row">
      <div class="grow"><div class="name">${esc(g)}</div></div>
      ${s.group === g ? '<span class="badge ok">当前</span>' : `<button class="mini-btn" data-join="${esc(g)}">加入</button>`}
      <button class="mini-btn danger" data-delete-group="${esc(g)}">删除</button>
    </div>`).join('');
  openModal({
    title: `任务组 — ${s.display_name}`,
    bodyHtml: `${rows ? `<div class="kv-list">${rows}</div>` : '<p style="color:var(--text-3)">还没有任务组，在下方新建一个。</p>'}
      <label>新建任务组并加入</label>
      <input type="text" id="new-group-name" placeholder="任务组名称" autocomplete="off">`,
    buttons: [
      { label: '取消 (Esc)', onClick: closeModal },
      { label: '创建并加入', cls: 'primary-btn', onClick: createAndJoin },
    ],
  });
  const body = $('#modal-body');
  body.addEventListener('click', async (e) => {
    const join = e.target.closest('[data-join]');
    if (join) {
      closeModal();
      await act('POST', `/api/sessions/${encodeURIComponent(s.id)}/group`, { group: join.dataset.join });
      return;
    }
    const del = e.target.closest('[data-delete-group]');
    if (del) {
      const name = del.dataset.deleteGroup;
      const ok = await modalConfirm({
        title: '删除任务组',
        message: `删除任务组「${name}」？组内会话不会被终止，只会被移出任务组。`,
        confirmLabel: '删除',
        danger: true,
      });
      if (ok) { await act('DELETE', `/api/groups/${encodeURIComponent(name)}`); modalGroup(s); }
    }
  });
  $('#new-group-name').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); createAndJoin(); }
  });
  async function createAndJoin() {
    const name = $('#new-group-name').value.trim();
    if (!name) { toast('请输入任务组名称', true); return; }
    closeModal();
    await act('POST', `/api/sessions/${encodeURIComponent(s.id)}/group`, { group: name });
  }
}

/* ---------- orchestration / help / new terminal ---------- */

function modalOrchestration() {
  const rules = (S.data && S.data.rules) || [];
  const runs = (S.data && S.data.runs) || [];
  const rulesHtml = rules.length ? rules.map((r) => `<div class="kv-row">
      <div class="grow"><div class="name">${esc(r.name)}</div>
      <div class="desc">${esc(r.from_selector)} 完成后 → 向 ${esc(r.to_selector)} 发送「${esc(r.send)}」${(r.wait_for || []).length ? `（等待 ${esc(r.wait_for.join('、'))}）` : ''}</div></div>
    </div>`).join('') : `<p style="color:var(--text-3)">尚未配置规则。在 <span class="mono-path">${esc(S.data.config_path)}</span> 的 <code>orchestrations</code> 中添加，例如：<br><span class="mono-path">{"name":"build→test","from":"builder","to":"tester","send":"run tests"}</span></p>`;
  const runsHtml = runs.length ? runs.slice(0, 12).map((r) => `<div class="kv-row">
      <span class="badge ${r.status === 'sent' ? 'ok' : 'fail'}">${r.status === 'sent' ? '已发送' : '失败'}</span>
      <div class="grow"><div class="name">${esc(r.rule)}</div>
      <div class="desc">${fmtClockSec(r.ts)} · ${esc(r.command)}${r.detail ? ' · ' + esc(r.detail) : ''}</div></div>
      ${r.status === 'failed' ? `<button class="mini-btn" data-retry="${r.id}">重试</button>` : ''}
    </div>`).join('') : '<p style="color:var(--text-3)">暂无执行记录</p>';
  openModal({
    title: '任务编排',
    wide: true,
    bodyHtml: `<div class="help-section"><h4>规则</h4><div class="kv-list">${rulesHtml}</div></div>
      <div class="help-section"><h4>最近执行</h4><div class="kv-list">${runsHtml}</div></div>`,
    buttons: [
      { label: '重新加载配置', onClick: async () => { closeModal(); await act('POST', '/api/orchestrations/reload'); } },
      { label: '关闭 (Esc)', onClick: closeModal },
    ],
  });
  $('#modal-body').addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-retry]');
    if (btn) {
      closeModal();
      await act('POST', `/api/orchestrations/retry/${btn.dataset.retry}`);
    }
  });
}

function modalHelp() {
  const rows = [
    ['选择上一个 / 下一个', '↑ ↓ 或 k j'], ['打开终端', 'Enter / 双击'], ['发送指令', 's'],
    ['中断', 'i'], ['终止会话', 'x'], ['重命名', 'r'], ['任务组', 'g'], ['忽略 / 恢复提醒', 'm'],
    ['状态过滤', '1 2 3 4 / 0'], ['按类型过滤', 'f'], ['按任务组过滤', 't'], ['搜索', '/'],
    ['清除过滤', 'Esc'], ['刷新', 'R'], ['导出', 'e'], ['任务编排', 'o'], ['帮助', '?'],
    ['新建托管终端', 'n'], ['鼠标右键菜单', '在会话行上右键'],
  ];
  openModal({
    title: '快捷键',
    wide: true,
    bodyHtml: `<div class="shortcut-grid">${rows.map(([k, v]) => `<div class="shortcut-row"><span>${esc(k)}</span><span>${esc(v)}</span></div>`).join('')}</div>
      <p style="margin-top:14px;color:var(--text-3);font-size:12.5px">终端视图：点击终端区域直接输入，双击 Esc 或点击右上角 ✕ 关闭；终端会话在服务端持续运行。</p>`,
    buttons: [{ label: '关闭 (Esc)', cls: 'primary-btn', onClick: closeModal }],
  });
}

function modalNewTerminal() {
  const knownCwds = Array.from(new Set([
    ...sessions().map((s) => s.cwd),
    ...terminals().map((t) => t.cwd),
  ].filter(Boolean))).slice(0, 20);
  const cwd = (sessions()[0] && sessions()[0].cwd) || (terminals()[0] && terminals()[0].cwd) || '';
  const presets = [
    ['', '交互式 shell'],
    ['claude', 'Claude Code'],
    ['codex', 'OpenAI Codex'],
    ['copilot', 'GitHub Copilot CLI'],
    ['opencode', 'OpenCode'],
    ['__custom__', '自定义命令…'],
  ];
  openModal({
    title: '新建托管终端',
    bodyHtml: `<label>预设</label>
      <select id="nt-preset">${presets.map(([v, l]) => `<option value="${v}">${l}</option>`).join('')}</select>
      <label>名称（可选）</label><input type="text" id="nt-name" placeholder="例如：work" autocomplete="off">
      <label>工作目录</label><input type="text" id="nt-cwd" list="nt-cwd-list" value="${esc(cwd)}" placeholder="/path/to/project" autocomplete="off">
      <datalist id="nt-cwd-list">${knownCwds.map((c) => `<option value="${esc(c)}"></option>`).join('')}</datalist>
      <label>启动命令</label><input type="text" id="nt-command" placeholder="留空打开交互式 shell" autocomplete="off">`,
    buttons: [
      { label: '取消 (Esc)', onClick: closeModal },
      { label: '创建并打开', cls: 'primary-btn', onClick: create },
    ],
  });
  const preset = $('#nt-preset');
  const cmd = $('#nt-command');
  preset.addEventListener('change', () => {
    if (preset.value === '__custom__') { cmd.focus(); return; }
    cmd.value = preset.value;
  });
  cmd.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); create(); } });
  async function create() {
    const body = {
      name: $('#nt-name').value.trim() || null,
      cwd: $('#nt-cwd').value.trim() || null,
      command: cmd.value.trim() || null,
    };
    try {
      const r = await fetch('/api/terminals', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const d = await r.json();
      if (!d.ok) { toast(d.message || '创建失败', true); return; }
      closeModal();
      await loadState();
      openTerminal(d.terminal.id, d.terminal.name);
    } catch (e) {
      toast('创建失败：' + e.message, true);
    }
  }
}

/* ---------- terminal overlay ---------- */

const ANSI_COLORS = {
  black: '#1b1e26', red: '#e06c75', green: '#98c379', brown: '#d19a66', blue: '#61afef',
  magenta: '#c678dd', cyan: '#56b6c2', white: '#d7dae0',
  brightblack: '#5c6370', brightred: '#ff7b86', brightgreen: '#b5e890', brightbrown: '#e5c07b',
  brightblue: '#7cc4ff', brightmagenta: '#de9bf0', brightcyan: '#7fd6e2', brightwhite: '#ffffff',
};

function colorCss(c, fallback) {
  if (!c || c === 'default') return fallback;
  if (ANSI_COLORS[c]) return ANSI_COLORS[c];
  if (/^[0-9a-fA-F]{6}$/.test(c)) return '#' + c;
  return fallback;
}

function charWidth(ch) {
  const code = ch.codePointAt(0);
  const wide = (code >= 0x1100 && code <= 0x115f) || (code >= 0x2e80 && code <= 0xa4cf) ||
    (code >= 0xac00 && code <= 0xd7a3) || (code >= 0xf900 && code <= 0xfaff) ||
    (code >= 0xfe30 && code <= 0xfe4f) || (code >= 0xff00 && code <= 0xff60) ||
    (code >= 0xffe0 && code <= 0xffe6) || (code >= 0x1f300 && code <= 0x1faff);
  return wide ? 2 : 1;
}

function runStyle(fg, bg, flags) {
  let f = colorCss(fg, ''), b = colorCss(bg, '');
  if (flags & 4) {  // reverse video
    const nf = b || '#dfe3ea', nb = f || '#0f1115';
    f = nf; b = nb;
  }
  const parts = [];
  if (f) parts.push(`color:${f}`);
  if (b) parts.push(`background:${b}`);
  if (flags & 1) parts.push('font-weight:700');
  if (flags & 2) parts.push('text-decoration:underline');
  if (flags & 8) parts.push('font-style:italic');
  if (flags & 16) parts.push('text-decoration:line-through');
  return parts.join(';');
}

function spanHtml(text, style) {
  return style ? `<span style="${style}">${esc(text)}</span>` : esc(text);
}

function renderScreenHtml(snap) {
  const [cx, cy] = snap.cursor || [-1, -1];
  if (!snap.rich) {
    return (snap.lines || []).map((line, y) => (y === cy ? esc(line) : esc(line))).join('\n');
  }
  const out = [];
  for (let y = 0; y < snap.rich.length; y++) {
    const runs = snap.rich[y] || [];
    let html = '';
    let col = 0;
    let cursorDone = false;
    for (const [text, fg, bg, flags] of runs) {
      const style = runStyle(fg, bg, flags);
      let buf = '';
      for (const ch of text) {
        if (y === cy && !cursorDone && col >= cx) {
          if (buf) { html += spanHtml(buf, style); buf = ''; }
          if (col > cx) html += ' '.repeat(col - cx);
          html += `<span class="cursor">${esc(ch)}</span>`;
          cursorDone = true;
          col += charWidth(ch);
          continue;
        }
        buf += ch;
        col += charWidth(ch);
      }
      if (buf) html += spanHtml(buf, style);
    }
    if (y === cy && !cursorDone) {
      html += ' '.repeat(Math.max(0, cx - col)) + '<span class="cursor"> </span>';
    }
    out.push(html);
  }
  return out.join('\n');
}

function updateTerminalAgent() {
  const badge = $('#terminal-agent');
  if (!S.term.id) { badge.hidden = true; return; }
  const s = sessions().find((x) => x.term_id === S.term.id && x.alive) ||
            sessions().find((x) => x.term_id === S.term.id);
  if (!s) { badge.hidden = true; return; }
  badge.hidden = false;
  badge.className = `terminal-agent st-${s.status}`;
  badge.innerHTML = `<span class="dot"></span>${esc(s.agent_type)} · ${esc(s.status_label)}`;
}

async function openTerminal(id, name) {
  S.term.id = id;
  S.term.name = name || '';
  S.term.scroll = 0;
  S.term.lastSnap = null;
  $('#terminal-name').textContent = name || '终端';
  $('#terminal-overlay').hidden = false;
  $('#terminal-text').textContent = '';
  updateTerminalAgent();
  await fitTerminal();
  focusTerminalInput();
  pollScreen();
  if (S.term.timer) clearInterval(S.term.timer);
  S.term.timer = setInterval(pollScreen, 200);
}

function closeTerminal() {
  if (S.term.timer) clearInterval(S.term.timer);
  S.term.timer = null;
  S.term.id = null;
  S.term.lastSnap = null;
  $('#terminal-overlay').hidden = true;
}

function focusTerminalInput() {
  const input = $('#terminal-input');
  setTimeout(() => input.focus({ preventScroll: true }), 20);
}

async function fitTerminal() {
  const el = $('#terminal-screen');
  const rect = el.getBoundingClientRect();
  const cols = Math.max(40, Math.floor((rect.width - 32) / 7.85));
  const rows = Math.max(10, Math.floor((rect.height - 28) / 17.95));
  if (!S.term.id) return;
  try {
    await fetch(`/api/terminals/${encodeURIComponent(S.term.id)}/resize`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cols, rows }),
    });
  } catch (e) { /* ignore */ }
}

async function pollScreen() {
  if (!S.term.id || S.term.polling) return;
  S.term.polling = true;
  const id = S.term.id;
  const scroll = S.term.scroll || 0;
  try {
    const r = await fetch(`/api/terminals/${encodeURIComponent(id)}/screen?scroll=${scroll}`, { cache: 'no-store' });
    if (!r.ok) {
      if (S.term.id === id) {
        $('#terminal-text').innerHTML = '<span style="color:#8b93a1">终端已结束，或已不可用。</span>';
        $('#terminal-scroll-hint').hidden = true;
      }
      return;
    }
    const snap = await r.json();
    if (S.term.id !== id) return;
    S.term.lastSnap = snap;
    S.term.scroll = snap.scroll || 0;
    S.term.maxScroll = snap.max_scroll || 0;
    let html = renderScreenHtml(snap);
    if (!snap.alive) html += '\n<span style="color:#8b93a1">[终端进程已退出]</span>';
    $('#terminal-text').innerHTML = html;
    const hint = $('#terminal-scroll-hint');
    if (S.term.scroll > 0) {
      hint.hidden = false;
      hint.textContent = `回看历史 · 距底部 ${S.term.scroll} 行（滚轮向下或按任意键返回）`;
    } else {
      hint.hidden = true;
    }
    updateTerminalAgent();
  } catch (e) { /* ignore */ } finally {
    S.term.polling = false;
  }
}

async function sendTerminal(body) {
  if (!S.term.id) return;
  try {
    await fetch(`/api/terminals/${encodeURIComponent(S.term.id)}/input`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    pollScreen();
  } catch (e) { /* ignore */ }
}

const TERM_KEYS = {
  Enter: 'enter', Backspace: 'backspace', Tab: 'tab', Escape: 'escape', Delete: 'delete', Insert: 'insert',
  ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right',
  Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown',
  F1: 'f1', F2: 'f2', F3: 'f3', F4: 'f4', F5: 'f5', F6: 'f6',
  F7: 'f7', F8: 'f8', F9: 'f9', F10: 'f10', F11: 'f11', F12: 'f12',
};
const TERM_CTRL_NAV = { ArrowUp: 'ctrl-up', ArrowDown: 'ctrl-down', ArrowLeft: 'ctrl-left', ArrowRight: 'ctrl-right', Home: 'ctrl-home', End: 'ctrl-end' };

function onTerminalKeydown(e) {
  if (!S.term.id) return;
  if (e.isComposing) return;
  // 回看历史时任意键先返回实时屏幕
  if (S.term.scroll > 0 && e.key !== 'Shift') {
    e.preventDefault();
    S.term.scroll = 0;
    pollScreen();
    return;
  }
  // Ctrl+Shift+C / Ctrl+Shift+V 交给浏览器复制粘贴
  if (e.ctrlKey && e.shiftKey) return;
  if (e.ctrlKey && !e.altKey && !e.metaKey) {
    if (TERM_CTRL_NAV[e.key]) { e.preventDefault(); sendTerminal({ key: TERM_CTRL_NAV[e.key] }); return; }
    if (/^[a-zA-Z]$/.test(e.key)) { e.preventDefault(); sendTerminal({ key: 'ctrl-' + e.key.toLowerCase() }); return; }
    return;
  }
  if (e.metaKey) return;
  if (e.altKey) {
    if (e.key.length === 1) { e.preventDefault(); sendTerminal({ data: '\x1b' + e.key }); }
    return;
  }
  if (e.key === 'Escape') {
    e.preventDefault();
    const now = Date.now();
    if (now - S.term.lastEsc < 450) { S.term.lastEsc = 0; closeTerminal(); }
    else { S.term.lastEsc = now; sendTerminal({ key: 'escape' }); }
    return;
  }
  if (e.shiftKey && e.key === 'Tab') { e.preventDefault(); sendTerminal({ key: 'shift-tab' }); return; }
  if (TERM_KEYS[e.key]) {
    e.preventDefault();
    sendTerminal({ key: TERM_KEYS[e.key] });
    return;
  }
  if (e.key.length === 1) {
    e.preventDefault();
    sendTerminal({ data: e.key });
  }
}

function onTerminalPaste(e) {
  if (!S.term.id) return;
  const text = (e.clipboardData || window.clipboardData).getData('text');
  if (text) {
    e.preventDefault();
    if (S.term.scroll > 0) { S.term.scroll = 0; }
    sendTerminal({ paste: text });
  }
}

function onTerminalWheel(e) {
  if (!S.term.id) return;
  e.preventDefault();
  const step = e.deltaMode === 1 ? 3 : Math.max(1, Math.min(10, Math.round(Math.abs(e.deltaY) / 40) || 1));
  if (e.deltaY < 0) S.term.scroll = Math.min(S.term.maxScroll || 0, (S.term.scroll || 0) + step);
  else S.term.scroll = Math.max(0, (S.term.scroll || 0) - step);
  pollScreen();
}

function copyTerminalScreen() {
  const snap = S.term.lastSnap;
  if (!snap) return;
  const text = (snap.lines || []).map((l) => l.replace(/\s+$/, '')).join('\n').replace(/\n+$/, '');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(() => toast('已复制当前屏幕文本'), () => toast('复制失败', true));
  } else {
    toast('当前浏览器不支持剪贴板 API', true);
  }
}

/* ---------- keyboard shortcuts ---------- */

function isTyping() {
  const el = document.activeElement;
  return el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable);
}

function moveSelection(delta) {
  if (S.tab !== 'agents') return;
  const vis = visibleSessions();
  if (!vis.length) return;
  let idx = vis.findIndex((s) => s.id === S.selectedId);
  if (idx < 0) idx = 0;
  idx = Math.max(0, Math.min(vis.length - 1, idx + delta));
  S.selectedId = vis[idx].id;
  loadHistory(S.selectedId);
  renderAgentList();
  renderDetail();
  const row = $(`.row[data-id="${CSS.escape(S.selectedId)}"]`);
  if (row) row.scrollIntoView({ block: 'nearest' });
}

function selected() { return selectedSession(); }

async function onGlobalKeydown(e) {
  if (!$('#terminal-overlay').hidden) return;  // 终端输入框处理
  if (!$('#modal-root').hidden) {
    if (e.key === 'Escape') {
      e.preventDefault();
      if (S.modal && S.modal.onEscape) S.modal.onEscape(); else closeModal();
    }
    return;
  }
  if (!$('#context-menu').hidden) {
    if (e.key === 'ArrowDown') { e.preventDefault(); moveContext(1); return; }
    if (e.key === 'ArrowUp') { e.preventDefault(); moveContext(-1); return; }
    if (e.key === 'Enter') { e.preventDefault(); if (S.ctxIndex >= 0) runContextItem(S.ctxIndex); return; }
    if (e.key === 'Escape') { e.preventDefault(); hideContextMenu(); return; }
  }
  if (isTyping()) {
    if (e.key === 'Escape') document.activeElement.blur();
    return;
  }
  const s = selected();
  switch (e.key) {
    case 'ArrowDown': case 'j': e.preventDefault(); moveSelection(1); break;
    case 'ArrowUp': case 'k': e.preventDefault(); moveSelection(-1); break;
    case 'Enter': if (s && S.tab === 'agents') { e.preventDefault(); openSessionTerminal(s); } break;
    case 's': if (s) modalSend(s); break;
    case 'i': if (s) confirmInterrupt(s); break;
    case 'x': if (s) confirmTerminate(s); break;
    case 'r': if (s) modalRename(s); break;
    case 'g': if (s) modalGroup(s); break;
    case 'm': if (s) act('POST', `/api/sessions/${encodeURIComponent(s.id)}/ignore`, { ignored: !s.ignored }); break;
    case '1': setStatusFilter('running'); break;
    case '2': setStatusFilter('waiting'); break;
    case '3': setStatusFilter('completed'); break;
    case '4': setStatusFilter('error'); break;
    case '0': setStatusFilter(null); break;
    case 'f': cycleAgentFilter(); break;
    case 't': cycleGroupFilter(); break;
    case '/': e.preventDefault(); $('#search').focus(); break;
    case 'Escape': clearFilters(); break;
    case 'R': loadState(); act('POST', '/api/refresh'); break;
    case 'e': downloadExport(); break;
    case 'o': modalOrchestration(); break;
    case 'n': modalNewTerminal(); break;
    case '?': modalHelp(); break;
    default: break;
  }
}

function setStatusFilter(status) {
  S.statusFilter = status;
  ensureSelection();
  render();
}

function cycleAgentFilter() {
  const types = Array.from(new Set(sessions().map((s) => s.agent_type))).sort();
  if (!types.length) return;
  if (!S.agentFilter) S.agentFilter = types[0];
  else {
    const i = types.indexOf(S.agentFilter);
    S.agentFilter = i + 1 < types.length ? types[i + 1] : '';
  }
  ensureSelection();
  render();
}

function cycleGroupFilter() {
  const groups = (S.data && S.data.groups) || [];
  if (!groups.length) { toast('尚未创建任务组（选中会话后按 g）', true); return; }
  if (!S.groupFilter) S.groupFilter = groups[0];
  else {
    const i = groups.indexOf(S.groupFilter);
    S.groupFilter = i + 1 < groups.length ? groups[i + 1] : '';
  }
  ensureSelection();
  render();
}

function clearFilters() {
  S.statusFilter = null;
  S.agentFilter = '';
  S.groupFilter = '';
  S.query = '';
  ensureSelection();
  render();
}

function downloadExport() {
  window.location.href = '/api/export?format=json';
  toast('已开始下载导出文件（JSON）');
}

/* ---------- events ---------- */

function bindEvents() {
  $('#summary').addEventListener('click', (e) => {
    const chip = e.target.closest('.chip');
    if (!chip) return;
    const v = chip.dataset.status;
    setStatusFilter(v === 'all' ? null : v);
  });

  $$('.tab').forEach((t) => t.addEventListener('click', () => {
    S.tab = t.dataset.tab;
    renderList();
  }));

  $('#search').addEventListener('input', (e) => {
    S.query = e.target.value;
    ensureSelection();
    renderAgentList();
    renderDetail();
  });
  $('#filter-agent').addEventListener('change', (e) => {
    S.agentFilter = e.target.value; ensureSelection(); render();
  });
  $('#filter-group').addEventListener('change', (e) => {
    S.groupFilter = e.target.value; ensureSelection(); render();
  });

  $('#list-head').addEventListener('click', (e) => {
    const cell = e.target.closest('[data-sort]');
    if (!cell) return;
    const f = cell.dataset.sort;
    if (S.sort.field === f) S.sort.desc = !S.sort.desc;
    else { S.sort.field = f; S.sort.desc = ['last_activity', 'status', 'source'].includes(f); }
    renderAgentList();
  });

  const list = $('#session-list');
  list.addEventListener('click', (e) => {
    const row = e.target.closest('.row');
    if (!row) return;
    if (S.selectedId !== row.dataset.id) {
      S.selectedId = row.dataset.id;
      loadHistory(S.selectedId);
      renderAgentList();
      renderDetail();
    }
  });
  list.addEventListener('dblclick', (e) => {
    const row = e.target.closest('.row');
    if (!row) return;
    const s = sessions().find((x) => x.id === row.dataset.id);
    if (s) openSessionTerminal(s);
  });
  list.addEventListener('contextmenu', (e) => {
    const row = e.target.closest('.row');
    if (!row) return;
    e.preventDefault();
    const s = sessions().find((x) => x.id === row.dataset.id);
    if (!s) return;
    if (S.selectedId !== s.id) {
      S.selectedId = s.id;
      loadHistory(S.selectedId);
      renderAgentList();
      renderDetail();
    }
    showContextMenu(e.clientX, e.clientY, sessionContextItems(s));
  });

  const termList = $('#terminal-list');
  termList.addEventListener('click', async (e) => {
    const open = e.target.closest('[data-term-open]');
    if (open) {
      const t = terminals().find((x) => x.id === open.dataset.termOpen);
      if (t) openTerminal(t.id, t.name);
      return;
    }
    const kill = e.target.closest('[data-term-kill]');
    if (kill) {
      e.stopPropagation();
      const t = terminals().find((x) => x.id === kill.dataset.termKill);
      if (!t) return;
      const ok = await modalConfirm({
        title: '终止终端',
        message: `终止终端「${t.name}」？其中的进程会全部结束，不可恢复。`,
        confirmLabel: '确认终止', danger: true,
      });
      if (ok) await act('DELETE', `/api/terminals/${encodeURIComponent(t.id)}`);
      return;
    }
    const row = e.target.closest('.term-row');
    if (row) {
      const t = terminals().find((x) => x.id === row.dataset.term);
      if (t) openTerminal(t.id, t.name);
    }
  });

  $('#detail').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-action]');
    if (!btn) return;
    const s = selected();
    if (!s) return;
    switch (btn.dataset.action) {
      case 'open': openSessionTerminal(s); break;
      case 'send': modalSend(s); break;
      case 'interrupt': confirmInterrupt(s); break;
      case 'terminate': confirmTerminate(s); break;
      case 'rename': modalRename(s); break;
      case 'group': modalGroup(s); break;
      case 'ignore': act('POST', `/api/sessions/${encodeURIComponent(s.id)}/ignore`, { ignored: !s.ignored }); break;
      default: break;
    }
  });

  const ctx = $('#context-menu');
  ctx.addEventListener('click', (e) => {
    const item = e.target.closest('.ctx-item');
    if (item) runContextItem(Number(item.dataset.idx));
  });
  ctx.addEventListener('mousemove', (e) => {
    const item = e.target.closest('.ctx-item');
    if (item) {
      S.ctxIndex = Number(item.dataset.idx);
      $$('.ctx-item', ctx).forEach((el) => el.classList.toggle('active', el === item));
    }
  });
  document.addEventListener('mousedown', (e) => {
    if (!$('#context-menu').hidden && !e.target.closest('#context-menu')) hideContextMenu();
  });

  $('#modal-close').addEventListener('click', () => {
    if (S.modal && S.modal.onEscape) S.modal.onEscape(); else closeModal();
  });
  $('#modal-root').addEventListener('mousedown', (e) => {
    if (e.target === $('#modal-root')) {
      if (S.modal && S.modal.onEscape) S.modal.onEscape(); else closeModal();
    }
  });

  $('#btn-refresh').addEventListener('click', () => { act('POST', '/api/refresh'); });
  $('#btn-orchestration').addEventListener('click', modalOrchestration);
  $('#btn-export').addEventListener('click', downloadExport);
  $('#btn-help').addEventListener('click', modalHelp);
  $('#btn-new-terminal').addEventListener('click', modalNewTerminal);

  $('#terminal-close').addEventListener('click', closeTerminal);
  $('#terminal-copy').addEventListener('click', copyTerminalScreen);
  $('#terminal-screen').addEventListener('click', focusTerminalInput);
  $('#terminal-screen').addEventListener('wheel', onTerminalWheel, { passive: false });
  const termInput = $('#terminal-input');
  termInput.addEventListener('keydown', onTerminalKeydown);
  termInput.addEventListener('paste', onTerminalPaste);
  termInput.addEventListener('input', () => {
    // 非键盘输入（如输入法）产生的文本
    if (termInput.value) {
      sendTerminal({ data: termInput.value });
      termInput.value = '';
    }
  });

  window.addEventListener('resize', () => {
    if (!S.term.id) return;
    clearTimeout(S.term.fitTimer);
    S.term.fitTimer = setTimeout(fitTerminal, 200);
  });

  document.addEventListener('keydown', onGlobalKeydown);
}

function connectEvents() {
  try {
    const es = new EventSource('/api/events');
    es.onmessage = (e) => {
      try {
        const d = JSON.parse(e.data);
        if (d.version && d.version !== S.version) loadState();
      } catch (err) { /* ignore */ }
    };
  } catch (e) { /* ignore */ }
}

async function boot() {
  bindEvents();
  await loadState();
  connectEvents();
  setInterval(() => {
    if (S.data) { renderAgentList(); renderDetail(); }
  }, 30000);
}

document.addEventListener('DOMContentLoaded', boot);
