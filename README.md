# OrchTerm

自带托管终端的多 Agent 工作台（PRD v0.4 实现，v0.5 架构）。

OrchTerm 的**本体是一个类似 tmux 的终端复用器**：服务端（守护进程）持有伪终端会话，终端里跑 shell 或任意命令，会话在客户端断开后仍然存活；在此之上自动发现 Agent 会话（Claude Code / Codex / Copilot CLI / OpenCode），并提供观测、轻量编排和浏览器工作台。

- 不依赖 tmux，也不依赖任何终端模拟器；纯 Linux/macOS 进程 + pty。
- 不修改 Agent，不读取 Agent 对话内容（只读进程信息和终端输出用于渲染）。
- 终端本体在命令行用（`orchterm new / attach / ls / kill`），可视化界面在浏览器里（`http://127.0.0.1:8787`）。

## 快速开始

```bash
cd /mnt/cephfs/yuejiaqi/docs/OrchTerm
pip install -e .                 # 依赖：fastapi / uvicorn / psutil / httpx / pyte
orchterm                         # 启动服务（守护进程 + Web 工作台），默认 http://127.0.0.1:8787
```

另开一个终端：

```bash
orchterm new -s work -c ~/proj    # 新建托管终端并附加进去（默认交互式 shell），在里面运行 claude / codex 等
# Ctrl-b d 分离，会话继续在服务端运行
orchterm attach work              # 重新附加
orchterm ls                       # 列出托管终端与发现的 Agent 会话（--json 查看完整字段）
orchterm kill work                # 终止托管终端
```

浏览器打开 `http://127.0.0.1:8787` 即进入 Web 工作台：所有 Agent 会话（包括托管终端里的，以及机器上其它终端里已经在跑的 Agent 进程）一目了然，可打开终端、发送指令、中断、终止、分组、编排。

其他命令：

```bash
orchterm send builder "run tests"                       # 向会话发送一条指令（按 id 或标签匹配）
orchterm report --status waiting --detail "等待确认"     # 在 Agent 进程内主动上报状态（自动找祖先 Agent 进程；可 --pid/--session/--tty）
orchterm export --format both                           # 导出 JSON + CSV 到 ~/.orchterm/exports/
orchterm init                                           # 生成默认配置 ~/.orchterm/config.json
```

## 终端本体（类 tmux）

| tmux | OrchTerm |
| --- | --- |
| `tmux new -s work` | `orchterm new -s work`（可 `-c 目录`，也可直接跟命令：`orchterm new -s agent claude`） |
| `tmux attach -t work` | `orchterm attach work`（不带参数则附加到最近一个） |
| `tmux ls` | `orchterm ls` |
| `tmux kill-session -t work` | `orchterm kill work` |
| 前缀键 `Ctrl-b` | `Ctrl-b d` 分离 |
| `tmux ls` 之外看不到 Agent | Web 工作台 + `orchterm ls` 统一展示 Agent 会话 |

- 每个托管终端是一个服务端 pty + 进程组，detach/attach 不中断进程；`new -d` 后台创建不附加。
- 终端屏幕由服务端用 `pyte` 维护（200KB 回放缓冲），附加时先回放最后内容，再实时转发。
- 终端窗口大小随客户端自适应（SIGWINCH）。
- 服务异常退出后旧终端不可恢复（只保留历史记录与元数据），重启服务后这些终端标记为已结束。

## Web 工作台

简洁的浅色工作台，顶部是状态汇总（全部 / 运行中 / 等待输入 / 已完成 / 异常，可点击过滤），左侧是会话列表或托管终端列表，右侧是选中会话的详情、操作按钮和状态历史。

- **会话列表**：状态、Agent 类型、标签/工作目录、终端位置、最后活动、来源（推断/上报）。表头点击排序，支持搜索、按类型/任务组过滤；等待输入的会话整行高亮。
- **详情面板**：打开终端、发送指令、中断、重命名、终止会话、任务组、忽略提醒；状态变化历史。
- **终端视图**：点击「打开」或双击会话进入终端浮层，直接键盘输入（含方向键、Ctrl-C/D/Z 等、粘贴），双击 Esc 或 ✕ 关闭；会话继续在服务端运行。
- **右键菜单**：会话行上右键弹出，支持方向键 + Enter。
- **弹窗**：发送指令、重命名、任务组管理、任务编排（规则 + 执行记录 + 失败重试）、新建终端、快捷键帮助；终止操作强制确认。

### 键盘快捷键

| 操作 | 键 |
| --- | --- |
| 选择上/下 | ↑ ↓ 或 k j |
| 打开终端 | Enter / 双击 |
| 发送指令 / 中断 / 终止 / 重命名 / 任务组 / 忽略提醒 | s / i / x / r / g / m |
| 状态过滤 运行中/等待/已完成/异常/清除 | 1 / 2 / 3 / 4 / 0 |
| 循环 Agent 过滤 / 循环任务组过滤 | f / t |
| 搜索 | / |
| 清除过滤 / 关闭弹窗 | Esc |
| 刷新 / 导出 / 编排 / 帮助 | R / e / o / ? |

## 状态与发现

- **发现**：扫描操作系统进程，匹配 `agent_rules` 正则。OrchTerm 托管终端里只看前台进程组；外部终端上的 Agent 按终端设备 + 前台进程组归类。同一终端命中多个类型时标为「未知」。
- **托管终端内**：除进程 CPU 外，还把 pty 输出活动作为活跃信号，等待输入判定比外部会话更准。
- **状态**：`运行中 / 等待输入 / 已完成 / 异常`
  - 推断：CPU 有增长或有输出 → 运行中；空闲超过 `idle_threshold_seconds` → 等待输入；进程退出 → 已完成。
  - 上报：`orchterm report` 写 `~/.orchterm/runtime/reports/`（`report_ttl_seconds` 内有效），优先于推断，界面标注「上报」。
- **保留**：已结束的会话保留 `retention_minutes`（默认 60 分钟）；服务重启后从 SQLite 恢复历史会话。

## 配置（`~/.orchterm/config.json`）

```json
{
  "host": "127.0.0.1",
  "port": 8787,
  "retention_minutes": 60,
  "idle_threshold_seconds": 3.0,
  "poll_interval": 1.0,
  "report_ttl_seconds": 10.0,
  "quiet_hours": {"start": "23:00", "end": "08:00"},
  "notifications": {"desktop": true, "webhook_url": null, "slack_webhook_url": null},
  "agent_rules": [
    {"type": "Claude Code", "patterns": ["(^|/)claude$", "@anthropic-ai/claude-code"]},
    {"type": "OpenAI Codex", "patterns": ["(^|/)codex$", "@openai/codex"]},
    {"type": "GitHub Copilot CLI", "patterns": ["(^|/)copilot$", "@github/copilot"]},
    {"type": "OpenCode", "patterns": ["(^|/)opencode$"]}
  ],
  "orchestrations": [
    {"name": "build→test", "from": "builder", "to": "tester", "send": "run tests"},
    {"name": "deploy", "from": "builder", "to": "deployer", "send": "ship", "wait_for": ["tester"]}
  ],
  "workspaces": []
}
```

- 编排选择器（`from` / `to` / `wait_for`）：会话自定义标签、Agent 类型、终端名称，或工作目录（完整路径或以 `/` 结尾的路径后缀）。
- 触发条件：`from` 会话从非完成状态变为已完成时，若 `wait_for` 中的会话均已存在且完成，则向第一个匹配 `to` 且仍存活的会话发送 `send`；每次触发记入 `orchestration_runs`，失败可在编排面板中重试。修改配置后在编排面板点「重新加载配置」（或调用 `POST /api/orchestrations/reload`）。
- 通知：桌面通知（`notify-send`，否则终端 OSC 9）、Webhook（POST 会话 JSON）、Slack Incoming Webhook；静默时段内或被「忽略提醒」的会话不触发。

## HTTP API（工作台与自动化用，默认仅监听 127.0.0.1）

```
GET    /api/state                     会话 + 终端 + 任务组 + 编排规则/记录
GET    /api/events                    SSE，状态变化时推送 version
POST   /api/refresh
POST   /api/sessions/{id}/send         {"text": "..."}
POST   /api/sessions/{id}/interrupt | terminate
POST   /api/sessions/{id}/rename       {"label": "..."}
POST   /api/sessions/{id}/ignore       {"ignored": true}
POST   /api/sessions/{id}/group        {"group": "..."}
GET    /api/sessions/{id}/history
POST   /api/groups {"name": "..."}     DELETE /api/groups/{name}
POST   /api/orchestrations/reload      POST /api/orchestrations/retry/{run_id}
POST   /api/report                     {"status": "...", "pid": 123, "detail": "..."}
GET    /api/terminals                  POST /api/terminals {"name","cwd","command","cols","rows"}
DELETE /api/terminals/{target}
POST   /api/terminals/{target}/input   {"data": "..."} 或 {"key": "ctrl-c"}
POST   /api/terminals/{target}/resize  {"cols": 120, "rows": 32}
GET    /api/terminals/{target}/screen  当前屏幕快照（行文本 + 光标）
GET    /api/export?format=json|csv&kind=sessions|history|commands
```

## 代码结构

```
orchterm/
  terminal.py      pty 会话（TerminalSession）与终端管理器：创建/读写/调整大小/终止、pyte 屏幕与回放缓冲
  service.py       守护进程核心：终端管理 + Agent 发现 + 状态历史 + 动作 + 编排 + 持久化
  discovery.py     进程扫描发现 Agent（托管终端内 + 外部终端）、状态推断、主动上报读取
  actions.py       发送指令 / 中断 / 终止（写入 pty 或进程信号；外部终端可尝试 TIOCSTI）
  orchestrator.py  任务链触发、依赖等待、失败重试
  notifier.py      桌面 / Webhook / Slack 通知、静默时段
  server.py        FastAPI：REST API、SSE、终端 attach 的 Unix socket 协议、静态资源
  cli.py           命令行：serve / new / attach / kill / ls / send / report / export / init
  static/          Web 工作台（index.html / styles.css / app.js）
  models.py config.py store.py
tests/
  test_core.py     终端会话、托管终端内 Agent 发现与操作、外部进程发现、端到端编排、存储、上报
  test_server.py   HTTP API 全流程与参数校验（FastAPI TestClient）
```

## 测试

```bash
python3 -m pytest tests/ -q     # 11 个测试
```

## 已知限制（PRD 中尚未实现的部分）

- 外部（非 OrchTerm 托管）终端上的 Agent 无法直接打开其终端；「发送指令」会尝试 TIOCSTI 注入，很多现代内核默认禁止，此时只能用中断 / 终止。需要完整操作的 Agent 请运行在 `orchterm new` 的托管终端里。
- 托管终端目前只支持重新打开浏览器终端视图和命令行 attach，不支持在多个浏览器标签间同步尺寸（以最后一次 resize 为准）。
- 5.10 「自定义状态推断规则」目前只暴露空闲阈值；多工作区（`workspaces`）仅保留配置项未使用。
- 终端屏幕只用于展示（文本 + 光标，不含颜色和鼠标事件），不支持在浏览器终端里用鼠标选择/滚动。
- 不支持终端分屏/多窗格，也没有 session 持久化到磁盘（服务重启后旧终端进程丢失）。
