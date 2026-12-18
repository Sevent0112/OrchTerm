# OrchTerm

自带托管终端的多 Agent 工作台。

一个终端复用器 + Agent 监控面板：服务端持有 pty 会话，终端里跑 shell 或任意 CLI；同时自动发现机器上正在运行的 AI 编程 Agent（Claude Code / Codex / Copilot CLI / OpenCode），在浏览器里统一查看状态、收发指令、编排任务。

## 能做什么

- **托管终端**：类似 tmux 的终端复用。进程跑在服务端，客户端断开后继续运行，随时重新连接。
- **自动发现 Agent**：扫描进程，认出托管终端里和其它终端里正在跑的 Claude Code / Codex / Copilot CLI / OpenCode 会话，不需要改 Agent 本身。
- **状态观测**：每个会话处于「运行中 / 等待输入 / 已完成 / 异常」，可点击筛选、搜索、按分组查看；等待输入的会话整行高亮，方便你知道该去哪个终端敲回车了。
- **终端工作区**：左侧是 Agent 状态栏，右侧是多窗口 / 分屏的终端工作区。终端输出通过 WebSocket 增量推送，输入即时生效；窗格可左右 / 上下分屏、复制屏幕、重连，布局保存在浏览器本地。
- **任务编排**：配置规则，让 A 会话完成时自动给 B 会话发消息；支持等待多个前置会话都完成、失败可重试。
- **提醒**：会话进入等待输入或结束时，弹桌面通知 / Webhook / Slack；可设置静默时段和按会话忽略。
- **导出**：导出会话列表、状态历史、指令记录为 JSON / CSV。

## 安装与启动

```bash
pip install -e .          # 依赖：fastapi / uvicorn / psutil / httpx / pyte
orchterm                  # 启动服务（守护进程 + Web 工作台）
```

默认监听 `http://127.0.0.1:8787`，浏览器打开即可。首次启动会在 `~/.orchterm/` 下生成配置和运行时目录。

## 使用托管终端

```bash
orchterm new -s work -c ~/proj    # 新建托管终端并附加进去（默认交互式 shell）
# 在里面运行 claude / codex / copilot / opencode 等
# Ctrl-b d 分离，会话继续在服务端运行

orchterm new -s agent claude      # 也可以直接指定要运行的命令
orchterm new -d -s bg -c ~/proj   # -d 后台创建不附加

orchterm ls                       # 列出托管终端和发现的 Agent 会话（--json 看完整字段）
orchterm attach work              # 重新附加到终端（不带参数则附加到最近一个）
orchterm kill work                # 终止托管终端
```

终端屏幕在服务端用 `pyte` 维护（200KB 回放缓冲），重新 attach 时先回放最后内容；窗口大小随客户端自适应。

## 在浏览器里干活

打开 `http://127.0.0.1:8787`：

- 顶部：状态汇总（全部 / 运行中 / 等待输入 / 已完成 / 异常），点击过滤。
- 左侧：Agent 会话状态栏 + 托管终端列表；下方是选中会话的详情、操作按钮和状态历史。支持搜索、按 Agent 类型 / 任务组过滤。
- 右侧：终端工作区。点「打开终端」或双击会话在新窗口中打开；窗口标签栏可切换 / 关闭窗口，`＋` 新建终端窗口。
- 每个终端窗格右上角可「向右分屏 / 向下分屏 / 关闭窗格」（关闭窗格不会结束服务端进程），标题栏右键菜单还提供复制屏幕、重新连接、终止终端进程；拖动分隔条调整比例。
- 窗格内直接键盘输入（方向键、Ctrl-C/D/Z、粘贴、输入法都支持），滚轮回看历史。
- 会话行右键弹出菜单（方向键 + Enter 操作）。

常用快捷键：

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
| 新建托管终端 | n |

## 从命令行操作

```bash
orchterm send builder "run tests"                    # 向会话发送一条指令（按 id 或标签匹配）
orchterm export --format both                        # 导出 JSON + CSV 到 ~/.orchterm/exports/
orchterm report --status waiting --detail "等待确认"  # 在 Agent 进程内主动上报状态
orchterm init                                        # 生成默认配置 ~/.orchterm/config.json
```

`report` 会自动寻找当前进程的祖先 Agent 进程，也可用 `--pid` / `--session` / `--tty` 指定。上报状态在 `report_ttl_seconds`（默认 10 秒）内有效，优先于自动推断。

## 状态是怎么来的

- **发现**：扫描操作系统进程，用 `agent_rules` 里的正则匹配。OrchTerm 托管终端里只看前台进程组；外部终端上的 Agent 按终端设备 + 前台进程组归类。
- **推断**：CPU 有增长或有输出 → 运行中；空闲超过 `idle_threshold_seconds` → 等待输入；进程退出 → 已完成。
- **保留**：已结束的会话保留 `retention_minutes`（默认 60 分钟）；服务重启后从 SQLite 恢复历史记录。
- **实时性**：托管终端有新输出时会立即触发状态刷新，默认 `poll_interval` 0.5 秒；浏览器通过 SSE 感知状态变化、通过 WebSocket 接收终端屏幕增量。

## 任务编排

在 `~/.orchterm/config.json` 的 `orchestrations` 里写规则：

```json
"orchestrations": [
  {"name": "build→test", "from": "builder", "to": "tester", "send": "run tests"},
  {"name": "deploy", "from": "builder", "to": "deployer", "send": "ship", "wait_for": ["tester"]}
]
```

- `from` 会话变为已完成时，若 `wait_for` 里的会话都已完成，就向第一个匹配 `to` 且还活着的会话发 `send`。
- 选择器可以是会话自定义标签、Agent 类型、终端名称，或工作目录（完整路径，或以 `/` 结尾的后缀）。
- 每次触发记入执行记录，失败可以在工作台的编排面板重试。
- 改完配置后点产品面板里的「重新加载配置」（或 `POST /api/orchestrations/reload`）生效。

## 通知

`notifications` 支持三种：桌面通知（`notify-send`，没有就终端 OSC 9）、Webhook（POST 会话 JSON）、Slack Incoming Webhook。`quiet_hours` 可设静默时段；被「忽略提醒」的会话不触发。

## 配置

配置文件在 `~/.orchterm/config.json`，首次启动时自动生成。常用项：

```json
{
  "host": "127.0.0.1",
  "port": 8787,
  "retention_minutes": 60,
  "idle_threshold_seconds": 3.0,
  "report_ttl_seconds": 10.0,
  "quiet_hours": {"start": "23:00", "end": "08:00"},
  "notifications": {"desktop": true, "webhook_url": null, "slack_webhook_url": null},
  "orchestrations": [],
  "agent_rules": [
    {"type": "Claude Code", "patterns": ["(^|/)claude$", "@anthropic-ai/claude-code"]},
    {"type": "OpenAI Codex", "patterns": ["(^|/)codex$", "@openai/codex"]},
    {"type": "GitHub Copilot CLI", "patterns": ["(^|/)copilot$", "@github/copilot"]},
    {"type": "OpenCode", "patterns": ["(^|/)opencode$"]}
  ]
}
```

`agent_rules` 里的正则匹配进程命令行；要支持别的 Agent，加一条规则即可。

## HTTP API

工作台和自动化脚本可以通过 REST API 操作，默认只监听 `127.0.0.1`：

```
GET    /api/state                      会话 + 终端 + 任务组 + 编排规则/记录
GET    /api/events                     SSE，状态变化时推送
POST   /api/sessions/{id}/send         {"text": "..."}
POST   /api/sessions/{id}/interrupt | terminate
POST   /api/sessions/{id}/rename       {"label": "..."}
POST   /api/sessions/{id}/ignore       {"ignored": true}
POST   /api/sessions/{id}/group        {"group": "..."}
GET    /api/sessions/{id}/history
POST   /api/groups                     DELETE /api/groups/{name}
POST   /api/orchestrations/reload      POST /api/orchestrations/retry/{run_id}
POST   /api/report                     {"status": "...", "pid": 123, "detail": "..."}
GET    /api/terminals                  POST /api/terminals
DELETE /api/terminals/{target}
POST   /api/terminals/{target}/input   {"data": "..."} 或 {"key": "ctrl-c"}
POST   /api/terminals/{target}/resize  {"cols": 120, "rows": 32}
GET    /api/terminals/{target}/screen  当前屏幕快照
GET    /api/export?format=json|csv&kind=sessions|history|commands
```

## Windows

Windows 上使用 ConPTY（依赖 `pywinpty`，`pip install -e .` 会自动安装）托管终端，默认 shell 为 PowerShell / cmd；进程发现与状态推断基于 psutil。`orchterm attach` 在 Windows 下通过 WebSocket 附加终端；外部终端不支持 TIOCSTI 注入，请把 Agent 跑在 `orchterm new` 的托管终端里。

## 测试

```bash
python3 -m pytest tests/ -q
```

## 已知限制

- 外部（非 OrchTerm 托管）终端上的 Agent 无法直接打开终端；「发送指令」尝试 TIOCSTI 注入，很多现代内核默认禁止，此时只能用中断 / 终止。需要完整操作请把 Agent 跑在 `orchterm new` 的托管终端里。
- 浏览器终端不支持用鼠标选中文本（复制请用「复制」按钮或 Ctrl+Shift+C），不支持鼠标点击事件（部分 TUI 应用依赖鼠标点击的场景）。
- 支持多个浏览器标签同时打开终端时以最后一次 resize 为准，不做尺寸同步。
- 终端进程不做磁盘持久化，服务异常退出后旧终端不可恢复（保留历史记录与元数据）。
- Windows 上外部终端（非托管）上的 Agent 只能发现状态，无法附加或注入输入。
- `workspaces` 配置项目前未使用。
