from __future__ import annotations

import hashlib
import json
import shlex
import threading
import time

from . import actions
from .config import config_path, load_config
from .discovery import AgentMatcher, Tracker, write_report
from .models import OrchestrationRule, STATUS_ORDER, Session, Status
from .notifier import notify_waiting
from .orchestrator import Orchestrator
from .store import Store
from .terminal import TerminalManager


class Service:
    """OrchTerm 守护进程的核心：终端管理 + Agent 发现 + 编排 + 持久化。"""

    def __init__(self):
        self.cfg = load_config()
        self.store = Store()
        self.terminals = TerminalManager(self.store)
        self.tracker = Tracker(self.cfg)
        self.orchestrator = Orchestrator(self.cfg, self.store, self._send_for_orchestration)
        self.store.mark_terminals_dead()  # 上次守护进程退出后旧终端已不存在
        self._meta: dict[str, dict] = {}
        for s in self.store.load_sessions():
            self._meta[s.id] = {"label": s.label, "ignored": s.ignored, "group": s.group}
        self._prev_status: dict[str, Status] = {}
        self._sessions: dict[str, Session] = {}
        self._stored: dict[str, Session] = {s.id: s for s in self.store.load_sessions()}
        self._lock = threading.RLock()
        self.version = 0
        self._digest = ""
        self.last_tick = 0.0
        self.refresh_event = threading.Event()

    # ---------- polling ----------

    def tick(self) -> dict:
        with self._lock:
            now = time.time()
            self.last_tick = now
            polled = self.tracker.poll(self.terminals.list())
            live_ids = set()
            for s in polled:
                live_ids.add(s.id)
                meta = self._meta.get(s.id)
                if meta:
                    s.label, s.ignored, s.group = meta["label"], meta["ignored"], meta["group"]
                prev = self._prev_status.get(s.id)
                if prev != s.status:
                    source = "reported" if s.reported else "inferred"
                    self.store.add_status_history(s.id, s.status, source, now)
                    if s.status == Status.WAITING and prev is not None and not s.ignored:
                        notify_waiting(self.cfg, s)
                    self._prev_status[s.id] = s.status
            self.store.save_sessions(polled, now)
            retention = float(self.cfg.get("retention_minutes", 60)) * 60
            self.store.prune_dead(now - retention)

            live = {s.id: s for s in polled}
            merged: dict[str, Session] = {}
            stale_alive: list[Session] = []
            for sid, stored in list(self._stored.items()):
                if sid in live:
                    continue
                if stored.alive:
                    stored.alive = False
                    stored.status = Status.COMPLETED
                    stored.reported = False
                    stale_alive.append(stored)
                if not stored.alive and now - stored.last_activity <= retention:
                    merged[sid] = stored
                else:
                    self._stored.pop(sid, None)
            for s in polled:
                self._stored[s.id] = s
            if stale_alive:
                self.store.save_sessions(stale_alive, now)
            merged.update(live)
            self._sessions = merged

            self.orchestrator.observe(list(live.values()))
            self._bump_version()
            return self._snapshot()

    def _bump_version(self) -> None:
        payload = self._snapshot(include_version=False)
        digest = hashlib.sha1(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        if digest != self._digest:
            self._digest = digest
            self.version += 1

    def _snapshot(self, include_version: bool = True) -> dict:
        sessions = sorted(self._sessions.values(),
                          key=lambda s: (STATUS_ORDER.index(s.status), -s.last_activity))
        data = {
            "sessions": [s.to_dict() for s in sessions],
            "terminals": [t.to_dict() for t in self.terminals.list() if t.alive],
            "groups": self.store.list_groups(),
            "runs": [r.__dict__ for r in self.store.list_runs(50)],
            "rules": [r.__dict__ for r in self._load_rules()],
            "config_path": str(config_path()),
            "idle_threshold": self.cfg.get("idle_threshold_seconds"),
        }
        if include_version:
            data["version"] = self.version
            data["now"] = time.time()
        return data

    def state(self) -> dict:
        with self._lock:
            return self._snapshot()

    def session(self, session_id: str) -> Session | None:
        with self._lock:
            return self._sessions.get(session_id)

    def _send_for_orchestration(self, sess: Session, text: str) -> tuple[bool, str]:
        return actions.send_command(sess, text, self.terminals)

    # ---------- agent session actions ----------

    def send(self, session_id: str, text: str) -> tuple[bool, str]:
        s = self.session(session_id)
        if not s:
            return False, "会话不存在"
        ok, msg = actions.send_command(s, text, self.terminals)
        self.store.add_command_history(session_id, text, "user", ok, time.time())
        self.tick()
        return ok, msg

    def interrupt(self, session_id: str) -> tuple[bool, str]:
        s = self.session(session_id)
        if not s:
            return False, "会话不存在"
        ok, msg = actions.interrupt(s, self.terminals)
        self.store.add_command_history(session_id, "^C", "user", ok, time.time())
        self.tick()
        return ok, msg

    def terminate(self, session_id: str) -> tuple[bool, str]:
        s = self.session(session_id)
        if not s:
            return False, "会话不存在"
        ok, msg = actions.terminate(s)
        self.store.add_command_history(session_id, "SIGTERM", "user", ok, time.time())
        self.tick()
        return ok, msg

    def rename(self, session_id: str, label: str) -> tuple[bool, str]:
        s = self.session(session_id)
        if not s:
            return False, "会话不存在"
        label = label.strip()
        self.store.set_label(session_id, label)
        self._meta.setdefault(session_id, {"label": "", "ignored": False, "group": ""})["label"] = label
        s.label = label
        self.tick()
        return True, f"已重命名为「{label or '（空）'}」"

    def set_ignored(self, session_id: str, ignored: bool) -> tuple[bool, str]:
        s = self.session(session_id)
        if not s:
            return False, "会话不存在"
        self.store.set_ignored(session_id, ignored)
        self._meta.setdefault(session_id, {"label": "", "ignored": False, "group": ""})["ignored"] = ignored
        s.ignored = ignored
        self.tick()
        return True, "已忽略该会话的等待提醒" if ignored else "已恢复该会话的等待提醒"

    def set_group(self, session_id: str, group: str) -> tuple[bool, str]:
        s = self.session(session_id)
        if not s:
            return False, "会话不存在"
        group = group.strip()
        if group:
            self.store.create_group(group)
        self.store.set_group(session_id, group)
        self._meta.setdefault(session_id, {"label": "", "ignored": False, "group": ""})["group"] = group
        s.group = group
        self.tick()
        return True, f"已加入任务组「{group}」" if group else "已移出任务组"

    def create_group(self, name: str) -> tuple[bool, str]:
        name = name.strip()
        if not name:
            return False, "任务组名称不能为空"
        self.store.create_group(name)
        self.tick()
        return True, f"已创建任务组「{name}」"

    def delete_group(self, name: str) -> tuple[bool, str]:
        self.store.delete_group(name)
        for sid, meta in self._meta.items():
            if meta.get("group") == name:
                meta["group"] = ""
        self.tick()
        return True, f"已删除任务组「{name}」"

    def session_history(self, session_id: str, limit: int = 30) -> list[dict]:
        return self.store.status_history(session_id, limit=limit)

    def session_commands(self, session_id: str, limit: int = 20) -> list[dict]:
        return [c for c in self.store.command_history(500) if c["session_id"] == session_id][:limit]

    # ---------- terminals ----------

    def create_terminal(self, name: str | None = None, cwd: str | None = None,
                        command: str | list[str] | None = None, cols: int = 120, rows: int = 32) -> dict:
        if isinstance(command, str):
            command = shlex.split(command) if command.strip() else None
        term = self.terminals.create(name=name, cwd=cwd, command=command, cols=cols, rows=rows)
        term.subscribe(lambda _data: self.refresh_event.set())
        self.tick()
        return term.to_dict()

    def terminal(self, target: str):
        return self.terminals.get(target)

    def terminal_input(self, target: str, data: str | None = None, key: str | None = None,
                       paste: str | None = None) -> tuple[bool, str]:
        t = self.terminals.get(target)
        if not t or not t.alive:
            return False, "终端不存在或已结束"
        try:
            if paste is not None:
                t.paste_text(paste)
            elif key:
                t.send_keys(key)
            elif data is not None:
                t.write(data.encode())
            else:
                return False, "缺少输入"
        except (RuntimeError, OSError, ValueError) as e:
            return False, f"输入失败: {e}"
        return True, ""

    def terminal_resize(self, target: str, cols: int, rows: int) -> bool:
        t = self.terminals.get(target)
        if not t or not t.alive:
            return False
        t.resize(cols, rows)
        return True

    def terminal_screen(self, target: str, scroll: int = 0) -> dict | None:
        t = self.terminals.get(target)
        if not t:
            return None
        snap = t.snapshot(scroll=scroll)
        snap.update({"id": t.id, "name": t.name})
        return snap

    def kill_terminal(self, target: str) -> tuple[bool, str]:
        ok, msg = self.terminals.kill(target)
        self.tick()
        return ok, msg

    def terminal_list(self) -> list[dict]:
        return [t.to_dict() for t in self.terminals.list() if t.alive]

    # ---------- orchestration / reports ----------

    def _load_rules(self) -> list[OrchestrationRule]:
        rules = []
        for r in self.cfg.get("orchestrations") or []:
            try:
                rules.append(OrchestrationRule(
                    name=r.get("name") or f"{r.get('from')} → {r.get('to')}",
                    from_selector=r["from"], to_selector=r["to"], send=r["send"],
                    wait_for=list(r.get("wait_for") or []),
                ))
            except KeyError:
                continue
        return rules

    def reload_config(self) -> tuple[bool, str]:
        self.cfg = load_config()
        self.tracker.cfg = self.cfg
        self.tracker.matcher = AgentMatcher(self.cfg.get("agent_rules") or [])
        self.orchestrator.cfg = self.cfg
        self.tick()
        return True, "已重新加载配置"

    def retry_run(self, run_id: int) -> tuple[bool, str]:
        ok, msg = self.orchestrator.retry(run_id, list(self._sessions.values()))
        self.tick()
        return ok, msg

    def report(self, status: str, detail: str = "", session_id: str = "",
               pid: int | None = None, tty: str | None = None) -> tuple[bool, str]:
        try:
            write_report(status, detail, session_id=session_id, pid=pid, tty=tty)
        except ValueError as e:
            return False, str(e)
        self.tick()
        return True, "状态已上报"

    def export_data(self) -> tuple[list[dict], list[dict], list[dict]]:
        return self.store.export_sessions(), self.store.export_history(), self.store.export_commands()
