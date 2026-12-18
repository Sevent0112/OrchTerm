/* OrchTerm Web 工作台 */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const S = {
  data: null,
  version: -1,
  selectedId: null,
  statusFilter: null,
  agentFilter: '',
  groupFilter: '',
  query: '',
  history: [],
  commands: [],
  historyFor: null,
  ctxItems: [],
  ctxIndex: -1,
  modal: null,
  loading: false,
  layout: { windows: [], activeWin: null },
  panes: new Map(), // leafId -> Pane
  charW: 7.8,
  lineH: 17.9,
};

const STATUS_META = {
  running: { label: '运行中', cls: 'status-running', color: '#3ddc84' },
  waiting: { label: '等待输入', cls: 'status-waiting', color: '#f5a524' },
  completed: { label: '已完成', cls: 'status-completed', color: '#8a93a3' },
  error: { label: '异常', cls: 'status-error', color: '#ff6b6b' },
};

function esc(v) {
  return String(v == null ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function uid() { return Math.random().toString(36).slice(2, 10); }

function fmtClock(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const now = new Date();
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  if (d.toDateString() === now.toDateString()) return `${hh}:${mm}`;
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${hh}:${mm}`;
}

function fmtClockSec(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, '0')).join(':');
}

function fmtRel(ts) {
  if (!ts) return '—';
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 5) return '刚刚';
  if (s < 60) return `${s}秒前`;
  if (s < 3600) return `${Math.floor(s / 60)}分钟前`;
  if (s < 86400) return `${Math.floor(s / 3600)}小时前`;
  return `${Math.floor(s / 86400)}天前`;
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

function toast(message, isError = false) {
  const root = $('#toast-root');
  const el = document.createElement('div');
  el.className = 'toast' + (isError ? ' error' : '');
  el.textContent = message;
  root.appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity .25s'; }, 3200);
  setTimeout(() => el.remove(), 3600);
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
    renderSidebar();
    updatePaneAgents();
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
    if (d.ok === false) toast(d.message || '操作失败', true);
    else if (d.message) toast(d.message);
    await loadState();
    return d;
  } catch (e) {
    toast('请求失败：' + e.message, true);
    return { ok: false, message: e.message };
  }
}

/* ---------- derived data ---------- */

function sessions() { return (S.data && S.data.sessions) || []; }
function terminals() { return (S.data && S.data.terminals) || []; }

function visibleSessions() {
  const q = S.query.trim().toLowerCase();
  return sessions().filter((s) => {
    if (S.statusFilter && s.status !== S.statusFilter) return false;
    if (S.agentFilter && s.agent_type !== S.agentFilter) return false;
    if (S.groupFilter && s.group !== S.groupFilter) return false;
    if (q) {
      const hay = `${s.label} ${s.cwd} ${s.agent_type} ${s.location} ${s.terminal_name}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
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
  if (!id) { renderDetail(); return; }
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

/* ---------- sidebar render ---------- */

function renderSidebar() {
  renderSummary();
  renderFilters();
  renderAgentList();
  renderDetail();
}

function renderSummary() {
  const all = sessions();
  const counts = { all: all.length, running: 0, waiting: 0, completed: 0, error: 0 };
  all.forEach((s) => { if (counts[s.status] !== undefined) counts[s.status] += 1; });
  const items = [
    { key: null, label: '全部', color: '#8a93a3', count: counts.all },
    { key: 'running', label: '运行中', color: '#3ddc84', count: counts.running },
    { key: 'waiting', label: '等待输入', color: '#f5a524', count: counts.waiting, extra: 'waiting' },
    { key: 'completed', label: '已完成', color: '#8a93a3', count: counts.completed },
    { key: 'error', label: '异常', color: '#ff6b6b', count: counts.error },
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

function renderAgentList() {
  const list = $('#session-list');
  const vis = visibleSessions();
  if (!vis.length) {
    const hasAny = sessions().length > 0;
    list.innerHTML = `<div class="empty-list">${hasAny ? '没有符合筛选条件的会话' : '还没有发现 Agent 会话。<br>新建终端并运行 Claude Code、Codex 等 Agent。'}</div>`;
    return;
  }
  const scroll = list.parentElement.scrollTop;
  list.innerHTML = vis.map((s) => {
    const waiting = s.status === 'waiting' ? ' waiting' : '';
    const selected = s.id === S.selectedId ? ' selected' : '';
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
    return `<div class="row${waiting}${selected}" data-id="${esc(s.id)}" title="${esc(tip)}">
      ${agentBadge(s.agent_type)}
      <div class="row-main">
        <div class="row-name"><span>${esc(s.display_name)}</span>${s.group ? `<span class="src-tag">${esc(s.group)}</span>` : ''}${s.reported ? '<span class="src-tag reported">上报</span>' : ''}</div>
        <div class="row-path">${esc(s.cwd)}</div>
      </div>
      <div class="row-side">
        <span class="time-cell">${fmtRel(s.last_activity)}</span>
        ${statusPill(s.status)}
      </div>
    </div>`;
  }).join('');
  list.parentElement.scrollTop = scroll;
}

function renderTerminalList() {
  const box = $('#terminal-list');
  if (!box) return;
  const terms = terminals();
  box.hidden = !terms.length;
  if (!terms.length) { box.innerHTML = ''; return; }
  box.innerHTML = terms.map((t) => `<div class="term-row" data-term="${esc(t.id)}">
      <span class="term-glyph">&gt;_</span>
      <span class="term-name">${esc(t.name)}</span>
      <span class="term-cwd" title="${esc(t.cwd)}">${esc(t.cwd)}</span>
      <button class="mini-btn" data-term-open="${esc(t.id)}">打开</button>
    </div>`).join('');
}

function renderDetail() {
  const panel = $('#detail');
  const s = selectedSession();
  if (!s) {
    panel.innerHTML = '<div class="detail-empty">选择一个会话查看详情与操作</div>';
    return;
  }
  const canOpenTerm = !!s.term_id;
  const hist = (S.historyFor === s.id ? S.history : []).slice(0, 6);
  const cmds = (S.historyFor === s.id ? S.commands : []).slice(0, 3);
  const cmdHtml = cmds.length ? cmds.map((c) => `<div class="tl-item">
      <span class="tl-time">${fmtClockSec(c.ts)}</span>
      <span class="tl-label" style="font-family:var(--mono);font-size:11px">${esc(c.command)}</span>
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
  }).join('') : '<div class="detail-empty" style="padding:4px 0">暂无状态变化记录</div>';

  panel.innerHTML = `
    <div class="detail-head">
      <div class="detail-title-row">${statusPill(s.status)}<span class="src-tag ${s.reported ? 'reported' : ''}">${esc(s.source_label)}</span></div>
      <div class="detail-title">${esc(s.display_name)}</div>
      <div class="detail-sub">${esc(s.cwd)}</div>
    </div>
    <div class="detail-section">
      <div class="action-grid">
        <button class="action-btn primary wide" data-action="open" ${canOpenTerm ? '' : 'disabled style="opacity:.45;cursor:not-allowed"'}>${canOpenTerm ? '打开终端' : '打开终端（仅托管终端可用）'}</button>
        <button class="action-btn" data-action="send">发送指令</button>
        <button class="action-btn" data-action="interrupt">中断</button>
        <button class="action-btn" data-action="rename">重命名</button>
        <button class="action-btn" data-action="group">任务组</button>
        <button class="action-btn" data-action="ignore">${s.ignored ? '恢复提醒' : '忽略提醒'}</button>
        <button class="action-btn danger" data-action="terminate">终止</button>
      </div>
    </div>
    <div class="detail-section">
      <dl class="meta-grid">
        <dt>Agent</dt><dd>${esc(s.agent_type)}</dd>
        <dt>位置</dt><dd class="mono">${esc(s.location || '—')}</dd>
        <dt>进程</dt><dd class="mono">PID ${s.pid ?? '—'}</dd>
        <dt>启动</dt><dd>${fmtClockSec(s.started_at)}</dd>
        <dt>最后活动</dt><dd>${fmtRel(s.last_activity)} <span style="color:var(--text-3)">(${fmtClockSec(s.last_activity)})</span></dd>
        ${s.group ? `<dt>任务组</dt><dd>${esc(s.group)}</dd>` : ''}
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
  menu.style.left = Math.max(8, Math.min(x, window.innerWidth - rect.width - 8)) + 'px';
  menu.style.top = Math.max(8, Math.min(y, window.innerHeight - rect.height - 8)) + 'px';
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
  if (!s.term_id) {
    toast('该会话运行在 OrchTerm 之外的终端，无法直接打开；请在原终端操作，或使用中断 / 终止。', true);
    return;
  }
  openTerminal(s.term_id, s.terminal_name);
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
    ['选择上一个 / 下一个', '↑ ↓ 或 k j'], ['打开终端', 'Enter / 双击会话'], ['发送指令', 's'],
    ['中断', 'i'], ['终止会话', 'x'], ['重命名', 'r'], ['任务组', 'g'], ['忽略 / 恢复提醒', 'm'],
    ['状态过滤', '1 2 3 4 / 0'], ['按类型过滤', 'f'], ['按任务组过滤', 't'], ['搜索', '/'],
    ['清除过滤', 'Esc'], ['刷新', 'R'], ['导出', 'e'], ['任务编排', 'o'], ['帮助', '?'],
    ['新建托管终端', 'n'], ['分屏', '窗格右上角按钮 / 右键'],
  ];
  openModal({
    title: '快捷键',
    wide: true,
    bodyHtml: `<div class="shortcut-grid">${rows.map(([k, v]) => `<div class="shortcut-row"><span>${esc(k)}</span><span>${esc(v)}</span></div>`).join('')}</div>
      <p style="margin-top:14px;color:var(--text-3);font-size:12px">终端窗格：点击直接输入，滚轮回看历史；窗格右上角可左右/上下分屏或关闭；终端进程在服务端持续运行，关闭窗格不会结束进程。</p>`,
    buttons: [{ label: '关闭 (Esc)', cls: 'primary-btn', onClick: closeModal }],
  });
}

function modalNewTerminal({ cwdDefault = null, onCreated = null } = {}) {
  const knownCwds = Array.from(new Set([
    ...sessions().map((s) => s.cwd),
    ...terminals().map((t) => t.cwd),
  ].filter(Boolean))).slice(0, 20);
  const cwd = cwdDefault || (sessions()[0] && sessions()[0].cwd) || (terminals()[0] && terminals()[0].cwd) || '';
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
    const t = await createTerminalApi(body);
    if (!t) return;
    closeModal();
    if (onCreated) onCreated(t);
    else openTerminal(t.id, t.name);
  }
}

async function createTerminalApi(body) {
  try {
    const r = await fetch('/api/terminals', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cols: 120, rows: 32, ...body }),
    });
    const d = await r.json();
    if (!d.ok) { toast(d.message || '创建失败', true); return null; }
    await loadState();
    return d.terminal;
  } catch (e) {
    toast('创建失败：' + e.message, true);
    return null;
  }
}

/* ---------- layout model ---------- */

function loadLayout() {
  try {
    const raw = localStorage.getItem('orchterm.layout.v1');
    if (!raw) return;
    const data = JSON.parse(raw);
    if (!data || !Array.isArray(data.windows)) return;
    S.layout = { windows: data.windows, activeWin: data.activeWin || (data.windows[0] && data.windows[0].id) || null };
  } catch (e) { /* ignore */ }
}

function saveLayout() {
  try {
    localStorage.setItem('orchterm.layout.v1', JSON.stringify(S.layout));
  } catch (e) { /* ignore */ }
}

function makeLeaf(termId, termName) {
  return { type: 'leaf', id: uid(), termId, termName: termName || termId };
}

function walkLeaves(node, fn) {
  if (!node) return;
  if (node.type === 'leaf') { fn(node); return; }
  node.children.forEach((c) => walkLeaves(c, fn));
}

function findLeafInNode(node, leafId) {
  if (!node) return null;
  if (node.type === 'leaf') return node.id === leafId ? node : null;
  for (const c of node.children) { const r = findLeafInNode(c, leafId); if (r) return r; }
  return null;
}

function findLeafByTerm(node, termId) {
  if (!node) return null;
  if (node.type === 'leaf') return node.termId === termId ? node : null;
  for (const c of node.children) { const r = findLeafByTerm(c, termId); if (r) return r; }
  return null;
}

function replaceNode(node, targetId, replacement) {
  if (!node) return null;
  if (node.type === 'leaf') return node.id === targetId ? replacement : node;
  node.children = node.children.map((c) => replaceNode(c, targetId, replacement));
  return node;
}

function removeLeafFromNode(node, leafId) {
  if (!node) return null;
  if (node.type === 'leaf') return node.id === leafId ? null : node;
  const kids = [];
  for (const c of node.children) {
    const r = removeLeafFromNode(c, leafId);
    if (r) kids.push(r);
  }
  if (!kids.length) return null;
  if (kids.length === 1) return kids[0];
  node.children = kids;
  node.sizes = kids.map(() => 1 / kids.length);
  return node;
}

function broadcastTree(node) {
  if (!node) return;
  if (node.type === 'leaf') { const p = S.panes.get(node.id); if (p) { p.leaf = node; p.setTitle(node.termName); } return; }
  node.children.forEach((c) => broadcastTree(c));
}

function findWindowByLeaf(leafId) {
  return S.layout.windows.find((w) => findLeafInNode(w.root, leafId)) || null;
}

function findWindowByTerm(termId) {
  for (const w of S.layout.windows) {
    const leaf = findLeafByTerm(w.root, termId);
    if (leaf) return { win: w, leaf };
  }
  return null;
}

/* ---------- pane (terminal view) ---------- */

function getPane(leaf) {
  let pane = S.panes.get(leaf.id);
  if (pane) return pane;
  pane = new Pane(leaf);
  S.panes.set(leaf.id, pane);
  return pane;
}

class Pane {
  constructor(leaf) {
    this.leaf = leaf;
    this.id = leaf.id;
    this.termId = leaf.termId;
    this.rich = [];
    this.cursor = [-1, -1];
    this.rows = 0;
    this.cols = 0;
    this.scroll = 0;
    this.maxScroll = 0;
    this.alive = true;
    this.lines = [];
    this.ws = null;
    this.closed = false;
    this.sentCols = 0;
    this.sentRows = 0;
    this.scrollTimer = null;
    this.reconnectTimer = null;
    this.wheelAcc = 0;
    this.el = this.buildDom();
    this.connect();
    this.ro = new ResizeObserver(() => this.fit());
    this.ro.observe(this.screenEl);
  }

  buildDom() {
    const el = document.createElement('div');
    el.className = 'leaf';
    el.dataset.leaf = this.id;
    el.innerHTML = `
      <div class="pane-head">
        <div class="pane-title"><span class="term-glyph">&gt;_</span><span class="name"></span></div>
        <span class="pane-agent" hidden><span class="dot"></span><span class="txt"></span></span>
        <div class="pane-tools">
          <button class="pane-btn" data-pane="split-row" title="向右分屏">◫</button>
          <button class="pane-btn" data-pane="split-col" title="向下分屏">⬓</button>
          <button class="pane-btn danger" data-pane="close" title="关闭窗格（进程继续运行）">✕</button>
        </div>
      </div>
      <div class="pane-screen">
        <div class="tscreen"></div>
        <div class="pane-scroll-hint" hidden></div>
        <div class="pane-dead" hidden></div>
      </div>
      <textarea class="pane-input" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false"></textarea>`;
    this.screenEl = $('.pane-screen', el);
    this.tscreenEl = $('.tscreen', el);
    this.hintEl = $('.pane-scroll-hint', el);
    this.deadEl = $('.pane-dead', el);
    this.agentEl = $('.pane-agent', el);
    this.nameEl = $('.pane-title .name', el);
    this.inputEl = $('.pane-input', el);
    this.setTitle(this.leaf.termName);

    el.addEventListener('mousedown', () => setActiveLeaf(this.id));
    el.addEventListener('focusin', () => setActiveLeaf(this.id));
    this.screenEl.addEventListener('click', () => { setActiveLeaf(this.id); this.inputEl.focus({ preventScroll: true }); });
    this.screenEl.addEventListener('wheel', (e) => this.onWheel(e), { passive: false });

    $('.pane-tools', el).addEventListener('click', (e) => {
      const btn = e.target.closest('[data-pane]');
      if (!btn) return;
      e.stopPropagation();
      if (btn.dataset.pane === 'split-row') splitPane(this, 'row');
      else if (btn.dataset.pane === 'split-col') splitPane(this, 'col');
      else if (btn.dataset.pane === 'close') closePane(this);
    });

    $('.pane-head', el).addEventListener('contextmenu', (e) => {
      e.preventDefault();
      showContextMenu(e.clientX, e.clientY, [
        { label: '向右分屏', action: () => splitPane(this, 'row') },
        { label: '向下分屏', action: () => splitPane(this, 'col') },
        { sep: true },
        { label: '复制屏幕文本', action: () => this.copyScreen() },
        { label: '重新连接', action: () => this.reconnect() },
        { sep: true },
        { label: '关闭窗格', action: () => closePane(this) },
        { label: '终止终端进程', danger: true, action: () => confirmKillTerminal(this) },
      ]);
    });

    const input = this.inputEl;
    input.addEventListener('keydown', (e) => this.onKeydown(e));
    input.addEventListener('paste', (e) => this.onPaste(e));
    input.addEventListener('input', () => {
      if (input.value) {
        const data = input.value;
        input.value = '';
        this.send({ op: 'input', data });
      }
    });
    input.addEventListener('compositionstart', () => { this.composing = true; });
    input.addEventListener('compositionend', () => { this.composing = false; });
    return el;
  }

  setTitle(name) {
    this.nameEl.textContent = name || this.termId;
  }

  connect() {
    this.closed = false;
    let url = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/terminals/${encodeURIComponent(this.termId)}`;
    let ws;
    try { ws = new WebSocket(url); } catch (e) { this.scheduleReconnect(); return; }
    this.ws = ws;
    ws.onmessage = (ev) => {
      if (this.ws !== ws) return;
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.t === 'snap') this.onSnap(msg);
      else if (msg.t === 'diff') this.onDiff(msg);
      else if (msg.t === 'closed') this.markClosed(msg.message || '终端已结束');
    };
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.ws = null;
      if (!this.closed && !this.destroyed) this.scheduleReconnect();
    };
    ws.onerror = () => {};
  }

  scheduleReconnect() {
    clearTimeout(this.reconnectTimer);
    this.reconnectTimer = setTimeout(() => { if (!this.closed && !this.destroyed) this.connect(); }, 1000);
  }

  reconnect() {
    this.closed = false;
    if (this.ws) { const ws = this.ws; this.ws = null; try { ws.close(); } catch (e) {} }
    this.connect();
  }

  destroy() {
    this.destroyed = true;
    clearTimeout(this.reconnectTimer);
    this.ro && this.ro.disconnect();
    if (this.ws) { try { this.ws.close(); } catch (e) {} this.ws = null; }
    this.el.remove();
  }

  send(obj) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      try { this.ws.send(JSON.stringify(obj)); } catch (e) { /* ignore */ }
    }
  }

  markClosed(message) {
    this.alive = false;
    this.deadEl.hidden = false;
    this.deadEl.textContent = message || '终端进程已退出';
  }

  /* ---------- screen rendering ---------- */

  onSnap(snap) {
    this.alive = snap.alive;
    this.deadEl.hidden = !!snap.alive;
    this.scroll = snap.scroll || 0;
    this.maxScroll = snap.max_scroll || 0;
    this.cursor = snap.cursor || [-1, -1];
    this.cols = snap.cols;
    this.rows = snap.rows;
    this.lines = snap.lines || [];
    this.rich = snap.rich || [];
    this.title = snap.title || '';
    const rowsEl = this.tscreenEl;
    while (rowsEl.children.length > this.rows) rowsEl.lastChild.remove();
    while (rowsEl.children.length < this.rows) {
      const div = document.createElement('div');
      div.className = 'trow';
      rowsEl.appendChild(div);
    }
    this.prevCursor = this.cursor.slice();
    for (let y = 0; y < this.rows; y++) this.renderRow(y);
    this.updateScrollUi();
  }

  onDiff(msg) {
    const oldCursor = this.prevCursor || this.cursor;
    const oldRow = oldCursor[1];
    this.cursor = msg.cursor || this.cursor;
    if (typeof msg.alive === 'boolean') {
      this.alive = msg.alive;
      this.deadEl.hidden = !!msg.alive;
    }
    if (typeof msg.max_scroll === 'number') this.maxScroll = msg.max_scroll;
    const rowsEl = this.tscreenEl;
    for (const [i, runs] of msg.rows || []) {
      if (i < this.rows) {
        this.rich[i] = runs;
        this.renderRow(i);
      }
    }
    if (oldRow !== this.cursor[1]) {
      if (oldRow >= 0 && oldRow < this.rows) this.renderRow(oldRow);
      if (this.cursor[1] >= 0 && this.cursor[1] < this.rows) this.renderRow(this.cursor[1]);
    }
    this.prevCursor = this.cursor.slice();
    this.updateScrollUi();
  }

  renderRow(y) {
    const el = this.tscreenEl.children[y];
    if (!el) return;
    const runs = this.rich[y] || [];
    const isCursorRow = this.scroll === 0 && this.cursor[1] === y && this.cursor[0] >= 0;
    el.innerHTML = rowHtml(runs, isCursorRow ? this.cursor[0] : -1);
  }

  updateScrollUi() {
    if (this.scroll > 0) {
      this.hintEl.hidden = false;
      this.hintEl.textContent = `回看历史 · 距底部 ${this.scroll} 行（滚轮向下或按任意键返回）`;
    } else {
      this.hintEl.hidden = true;
    }
  }

  /* ---------- sizing ---------- */

  fit() {
    if (!this.el.isConnected || !this.el.offsetParent) return;
    const w = this.tscreenEl.clientWidth;
    const h = this.tscreenEl.clientHeight;
    if (w < 40 || h < 30) return;
    const cols = Math.max(20, Math.floor(w / S.charW));
    const rows = Math.max(5, Math.floor(h / S.lineH));
    if (cols === this.sentCols && rows === this.sentRows) return;
    this.sentCols = cols;
    this.sentRows = rows;
    this.send({ op: 'resize', cols, rows });
  }

  focus() {
    setActiveLeaf(this.id);
    this.inputEl.focus({ preventScroll: true });
  }

  /* ---------- input ---------- */

  onKeydown(e) {
    if (e.isComposing || e.keyCode === 229) return;
    if (this.scroll > 0 && e.key !== 'Shift' && e.key !== 'Control' && e.key !== 'Alt' && e.key !== 'Meta') {
      e.preventDefault();
      this.scroll = 0;
      this.send({ op: 'scroll', scroll: 0 });
      return;
    }
    if (e.ctrlKey && e.shiftKey) return;  // Ctrl+Shift+C / V 交给浏览器复制粘贴
    if (e.ctrlKey && !e.altKey && !e.metaKey) {
      if (TERM_CTRL_NAV[e.key]) { e.preventDefault(); this.send({ op: 'key', key: TERM_CTRL_NAV[e.key] }); return; }
      if (/^[a-zA-Z]$/.test(e.key)) { e.preventDefault(); this.send({ op: 'key', key: 'ctrl-' + e.key.toLowerCase() }); return; }
      return;
    }
    if (e.metaKey) return;
    if (e.altKey) {
      if (e.key.length === 1) { e.preventDefault(); this.send({ op: 'input', data: '\x1b' + e.key }); }
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      this.send({ op: 'key', key: 'escape' });
      return;
    }
    if (e.shiftKey && e.key === 'Tab') { e.preventDefault(); this.send({ op: 'key', key: 'shift-tab' }); return; }
    if (TERM_KEYS[e.key]) { e.preventDefault(); this.send({ op: 'key', key: TERM_KEYS[e.key] }); return; }
    if (e.key.length === 1) { e.preventDefault(); this.send({ op: 'input', data: e.key }); }
  }

  onPaste(e) {
    const text = (e.clipboardData || window.clipboardData).getData('text');
    if (text) {
      e.preventDefault();
      this.send({ op: 'paste', text });
    }
  }

  onWheel(e) {
    e.preventDefault();
    const step = e.deltaMode === 1 ? 3 : Math.max(1, Math.min(12, Math.round(Math.abs(e.deltaY) / 30) || 1));
    if (e.deltaY < 0) this.scroll = Math.min(this.maxScroll || 0, (this.scroll || 0) + step);
    else this.scroll = Math.max(0, (this.scroll || 0) - step);
    clearTimeout(this.scrollTimer);
    this.scrollTimer = setTimeout(() => this.send({ op: 'scroll', scroll: this.scroll }), 30);
  }

  copyScreen() {
    const text = (this.lines || []).map((l) => l.replace(/\s+$/, '')).join('\n').replace(/\n+$/, '');
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => toast('已复制当前屏幕文本'), () => toast('复制失败', true));
    } else {
      toast('当前浏览器不支持剪贴板 API', true);
    }
  }

  updateAgent() {
    const s = sessions().find((x) => x.term_id === this.termId && x.alive) ||
              sessions().find((x) => x.term_id === this.termId);
    if (!s) { this.agentEl.hidden = true; return; }
    this.agentEl.hidden = false;
    this.agentEl.className = `pane-agent st-${s.status}`;
    $('.txt', this.agentEl).textContent = `${s.agent_type} · ${s.status_label}`;
  }
}

const TERM_KEYS = {
  Enter: 'enter', Backspace: 'backspace', Tab: 'tab', Escape: 'escape', Delete: 'delete', Insert: 'insert',
  ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right',
  Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown',
  F1: 'f1', F2: 'f2', F3: 'f3', F4: 'f4', F5: 'f5', F6: 'f6',
  F7: 'f7', F8: 'f8', F9: 'f9', F10: 'f10', F11: 'f11', F12: 'f12',
};
const TERM_CTRL_NAV = { ArrowUp: 'ctrl-up', ArrowDown: 'ctrl-down', ArrowLeft: 'ctrl-left', ArrowRight: 'ctrl-right', Home: 'ctrl-home', End: 'ctrl-end' };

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
  if (flags & 4) {
    const nf = b || '#dfe3ea', nb = f || '#0b0d11';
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

function rowHtml(runs, cx) {
  let html = '';
  let col = 0;
  let cursorDone = false;
  for (const [text, fg, bg, flags] of runs) {
    const style = runStyle(fg, bg, flags);
    let buf = '';
    for (const ch of text) {
      if (cx >= 0 && !cursorDone && col >= cx) {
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
  if (cx >= 0 && !cursorDone) {
    html += ' '.repeat(Math.max(0, cx - col)) + '<span class="cursor"> </span>';
  }
  return html;
}

function measureFont() {
  const probe = document.createElement('div');
  probe.className = 'tscreen';
  probe.style.cssText = 'position:absolute;visibility:hidden;left:-9999px;top:-9999px;width:auto;height:auto;inset:auto;';
  const row = document.createElement('div');
  row.className = 'trow';
  row.textContent = 'MMMMMMMMMM';
  probe.appendChild(row);
  document.body.appendChild(probe);
  const rowStyle = getComputedStyle(row);
  const canvas = measureFont.canvas || (measureFont.canvas = document.createElement('canvas'));
  const ctx = canvas.getContext('2d');
  ctx.font = `${rowStyle.fontWeight} ${rowStyle.fontSize} ${rowStyle.fontFamily}`;
  S.charW = Math.max(4, ctx.measureText('MMMMMMMMMM').width / 10);
  S.lineH = Math.max(10, parseFloat(rowStyle.height) || parseFloat(rowStyle.lineHeight) || 18);
  probe.remove();
}

/* ---------- workspace rendering ---------- */

function activeWindow() {
  return S.layout.windows.find((w) => w.id === S.layout.activeWin) || null;
}

function setActiveWindow(id) {
  S.layout.activeWin = id;
  saveLayout();
  renderWorkspace();
}

function setActiveLeaf(leafId) {
  const win = findWindowByLeaf(leafId);
  if (!win) return;
  let changed = false;
  if (S.layout.activeWin !== win.id) { S.layout.activeWin = win.id; changed = true; }
  if (win.activeLeaf !== leafId) { win.activeLeaf = leafId; changed = true; }
  if (changed) { saveLayout(); renderWindowBar(); applyActiveClasses(); }
}

function applyActiveClasses() {
  const win = activeWindow();
  for (const [id, pane] of S.panes) {
    const inWin = win && findLeafInNode(win.root, id);
    pane.el.classList.toggle('active', !!(inWin && win.activeLeaf === id));
  }
}

function renderWorkspace() {
  renderWindowBar();
  renderTrees();
  renderEmptyState();
  applyActiveClasses();
}

function renderEmptyState() {
  $('#workspace-empty').hidden = S.layout.windows.length > 0;
}

function renderWindowBar() {
  const bar = $('#window-bar');
  bar.innerHTML = S.layout.windows.map((w) => {
    const first = firstLeaf(w.root);
    const name = first ? (first.termName || first.termId) : '终端';
    return `<button class="win-tab ${w.id === S.layout.activeWin ? 'active' : ''}" data-win="${esc(w.id)}">
      <span>${esc(name)}</span>
      <span class="win-close" data-win-close="${esc(w.id)}" title="关闭窗口">✕</span>
    </button>`;
  }).join('') + '<button class="win-add" id="win-add" title="新建终端窗口">＋</button>';
}

function firstLeaf(node) {
  if (!node) return null;
  if (node.type === 'leaf') return node;
  return firstLeaf(node.children[0]);
}

function renderTrees() {
  const body = $('#workspace-body');
  body.innerHTML = '';
  for (const w of S.layout.windows) {
    const view = document.createElement('div');
    view.className = 'win-view' + (w.id === S.layout.activeWin ? ' active' : '');
    view.dataset.win = w.id;
    view.appendChild(renderNode(w, w.root));
    body.appendChild(view);
  }
  // 清理已移除窗口关联的窗格
  const liveLeaves = new Set();
  for (const w of S.layout.windows) walkLeaves(w.root, (l) => liveLeaves.add(l.id));
  for (const [id, pane] of S.panes) {
    if (!liveLeaves.has(id)) { pane.destroy(); S.panes.delete(id); }
  }
  requestAnimationFrame(() => {
    for (const pane of S.panes.values()) pane.fit();
  });
}

function renderNode(win, node) {
  if (node.type === 'leaf') {
    const pane = getPane(node);
    pane.leaf = node;
    pane.setTitle(node.termName);
    pane.el.style.flex = '';
    return pane.el;
  }
  const div = document.createElement('div');
  div.className = 'split ' + (node.dir === 'row' ? 'row' : 'col');
  const refs = node.children.map((c) => renderNode(win, c));
  let k = 0;
  node.children.forEach((c, i) => {
    refs[i].style.flex = `${node.sizes[i]} 1 0%`;
    div.appendChild(refs[i]);
    if (i < node.children.length - 1) {
      const divider = document.createElement('div');
      divider.className = 'split-divider';
      divider.addEventListener('pointerdown', (e) => startDrag(e, div, node));
      div.appendChild(divider);
    }
    k++;
  });
  return div;
}

function startDrag(e, container, node) {
  e.preventDefault();
  const isRow = node.dir === 'row';
  const rect = container.getBoundingClientRect();
  const total = isRow ? rect.width : rect.height;
  const start = isRow ? e.clientX : e.clientY;
  const startSizes = node.sizes.slice();
  const idx = node.children.findIndex((c) => c === node.children[0]);
  const before = startSizes[0];
  // 目前只支持两个子节点的简单拖拽
  const divider = e.currentTarget;
  divider.classList.add('dragging');
  const onMove = (ev) => {
    const pos = (isRow ? ev.clientX : ev.clientY) - start;
    const frac = Math.max(0.1, Math.min(0.9, (start + pos - (isRow ? rect.left : rect.top)) / total));
    const delta = frac - before;
    const a = Math.max(0.1, Math.min(0.9, before + delta));
    node.sizes = [a, 1 - a];
    const els = Array.from(container.children).filter((c) => !c.classList.contains('split-divider'));
    els.forEach((el, i) => { el.style.flex = `${node.sizes[i]} 1 0%`; });
  };
  const onUp = () => {
    divider.classList.remove('dragging');
    window.removeEventListener('pointermove', onMove);
    window.removeEventListener('pointerup', onUp);
    for (const pane of S.panes.values()) pane.fit();
    saveLayout();
  };
  window.addEventListener('pointermove', onMove);
  window.addEventListener('pointerup', onUp);
}

/* ---------- pane operations ---------- */

function ensureWindowForTerm(termId, name) {
  const existing = findWindowByTerm(termId);
  if (existing) {
    S.layout.activeWin = existing.win.id;
    existing.win.activeLeaf = existing.leaf.id;
    saveLayout();
    renderWorkspace();
    const pane = S.panes.get(existing.leaf.id);
    if (pane) pane.focus();
    return;
  }
  const leaf = makeLeaf(termId, name);
  const win = { id: uid(), root: leaf, activeLeaf: leaf.id };
  S.layout.windows.push(win);
  S.layout.activeWin = win.id;
  saveLayout();
  renderWorkspace();
  const pane = getPane(leaf);
  requestAnimationFrame(() => { pane.fit(); pane.focus(); });
}

function openTerminal(termId, name) {
  ensureWindowForTerm(termId, name);
}

async function splitPane(pane, dir) {
  const win = findWindowByLeaf(pane.id);
  if (!win) return;
  const t = terminals().find((x) => x.id === pane.termId);
  const cwd = t ? t.cwd : null;
  const created = await createTerminalApi({ cwd });
  if (!created) return;
  const leaf = makeLeaf(created.id, created.name);
  win.root = replaceNode(win.root, pane.id, { type: 'split', dir, sizes: [0.5, 0.5], children: [pane.leaf, leaf] });
  win.activeLeaf = leaf.id;
  saveLayout();
  renderWorkspace();
  const newPane = getPane(leaf);
  requestAnimationFrame(() => { newPane.fit(); newPane.focus(); });
}

function closePane(pane) {
  const win = findWindowByLeaf(pane.id);
  if (!win) return;
  win.root = removeLeafFromNode(win.root, pane.id);
  if (!win.root) {
    S.layout.windows = S.layout.windows.filter((w) => w.id !== win.id);
    if (S.layout.activeWin === win.id) S.layout.activeWin = (S.layout.windows[0] && S.layout.windows[0].id) || null;
  } else if (win.activeLeaf === pane.id) {
    const first = firstLeaf(win.root);
    win.activeLeaf = first ? first.id : null;
  }
  pane.destroy();
  S.panes.delete(pane.id);
  saveLayout();
  renderWorkspace();
}

function closeWindow(winId) {
  const win = S.layout.windows.find((w) => w.id === winId);
  if (!win) return;
  walkLeaves(win.root, (l) => {
    const p = S.panes.get(l.id);
    if (p) { p.destroy(); S.panes.delete(l.id); }
  });
  S.layout.windows = S.layout.windows.filter((w) => w.id !== winId);
  if (S.layout.activeWin === winId) S.layout.activeWin = (S.layout.windows[0] && S.layout.windows[0].id) || null;
  saveLayout();
  renderWorkspace();
}

async function confirmKillTerminal(pane) {
  const t = terminals().find((x) => x.id === pane.termId);
  const ok = await modalConfirm({
    title: '终止终端',
    message: `终止终端「${t ? t.name : pane.termId}」？其中的进程会全部结束，不可恢复。`,
    confirmLabel: '确认终止', danger: true,
  });
  if (!ok) return;
  await act('DELETE', `/api/terminals/${encodeURIComponent(pane.termId)}`);
  pane.markClosed('终端已被终止');
}

/* ---------- agent panes ---------- */

function updatePaneAgents() {
  for (const pane of S.panes.values()) pane.updateAgent();
  renderAgentList();
  renderDetail();
}

/* ---------- keyboard shortcuts (sidebar) ---------- */

function isTyping() {
  const el = document.activeElement;
  return el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable);
}

function moveSelection(delta) {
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
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const s = selected();
  switch (e.key) {
    case 'ArrowDown': case 'j': e.preventDefault(); moveSelection(1); break;
    case 'ArrowUp': case 'k': e.preventDefault(); moveSelection(-1); break;
    case 'Enter': if (s) { e.preventDefault(); openSessionTerminal(s); } break;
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
  renderSidebar();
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
  renderSidebar();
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
  renderSidebar();
}

function clearFilters() {
  S.statusFilter = null;
  S.agentFilter = '';
  S.groupFilter = '';
  S.query = '';
  ensureSelection();
  renderSidebar();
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

  $('#search').addEventListener('input', (e) => {
    S.query = e.target.value;
    ensureSelection();
    renderAgentList();
    renderDetail();
  });
  $('#filter-agent').addEventListener('change', (e) => {
    S.agentFilter = e.target.value; ensureSelection(); renderSidebar();
  });
  $('#filter-group').addEventListener('change', (e) => {
    S.groupFilter = e.target.value; ensureSelection(); renderSidebar();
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

  $('#terminal-list').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-term-open]');
    if (!btn) return;
    const t = terminals().find((x) => x.id === btn.dataset.termOpen);
    if (t) openTerminal(t.id, t.name);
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

  $('#window-bar').addEventListener('click', (e) => {
    const close = e.target.closest('[data-win-close]');
    if (close) {
      e.stopPropagation();
      closeWindow(close.dataset.winClose);
      return;
    }
    const tab = e.target.closest('[data-win]');
    if (tab) { setActiveWindow(tab.dataset.win); return; }
    if (e.target.closest('#win-add')) modalNewTerminal();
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
  $('#btn-new-terminal').addEventListener('click', () => modalNewTerminal());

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
  measureFont();
  loadLayout();
  bindEvents();
  await loadState();
  renderWorkspace();
  for (const w of S.layout.windows) broadcastTree(w.root);
  for (const pane of S.panes.values()) pane.fit();
  connectEvents();
  // 兜底轮询与时间刷新
  setInterval(() => { if (S.data) { renderAgentList(); renderDetail(); } }, 15000);
  setInterval(() => { if (S.data) loadState(); }, 8000);
}

document.addEventListener('DOMContentLoaded', boot);
