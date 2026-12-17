from __future__ import annotations

import json
import time

from .models import Session, Status
from .store import Store

FIRED_KEY = "orchestration_fired"


def selector_matches(selector: str, sess: Session) -> bool:
    s = selector.strip()
    if not s:
        return False
    if sess.label and sess.label == s:
        return True
    if sess.agent_type == s:
        return True
    if sess.terminal_name and sess.terminal_name == s:
        return True
    if sess.term_id and sess.term_id == s:
        return True
    cwd = sess.cwd.rstrip("/")
    if cwd == s or cwd.endswith("/" + s.lstrip("/")):
        return True
    return False


class Orchestrator:
    """会话 A 完成后向会话 B 发送预设指令；支持依赖等待。"""

    def __init__(self, cfg: dict, store: Store, send_fn):
        self.cfg = cfg
        self.store = store
        self.send_fn = send_fn
        self._prev: dict[str, Status] = {}
        self._fired: set[str] = set(json.loads(store.get_kv(FIRED_KEY) or "[]"))

    def _persist_fired(self) -> None:
        self.store.set_kv(FIRED_KEY, json.dumps(sorted(self._fired)[-500:]))

    def _key(self, idx: int, sess: Session) -> str:
        return f"{idx}:{sess.id}:{sess.started_at:.0f}"

    def observe(self, sessions: list[Session]) -> list[str]:
        """检查状态变化，触发满足条件的规则；返回触发的运行描述。"""
        triggered: list[str] = []
        blocked: set[str] = set()
        rules = self.cfg.get("orchestrations") or []
        for idx, rule in enumerate(rules):
            frm = rule.get("from")
            to = rule.get("to")
            command = rule.get("send")
            if not frm or not to or not command:
                continue
            name = rule.get("name") or f"{frm} → {to}"
            wait_for = rule.get("wait_for") or []
            for sess in sessions:
                if not selector_matches(frm, sess) or sess.status != Status.COMPLETED:
                    continue
                key = self._key(idx, sess)
                if key in self._fired:
                    continue
                if self._prev.get(sess.id) == Status.COMPLETED:
                    continue
                # 依赖等待：所有 wait_for 目标都已完成
                if wait_for:
                    deps_done = all(
                        any(selector_matches(dep, s) and s.status == Status.COMPLETED for s in sessions)
                        for dep in wait_for
                    )
                    if not deps_done:
                        blocked.add(sess.id)
                        continue
                target = next(
                    (s for s in sessions if selector_matches(to, s) and s.alive), None
                )
                self._fired.add(key)
                self._persist_fired()
                if target is None:
                    self.store.add_run(name, sess.id, "", command, "failed", "目标会话不存在或已结束")
                    triggered.append(f"{name} 失败：目标会话不可用")
                    continue
                ok, msg = self.send_fn(target, command)
                self.store.add_run(name, sess.id, target.id, command, "sent" if ok else "failed", msg)
                triggered.append(f"{name} 已触发" if ok else f"{name} 失败：{msg}")
        self._prev = {s.id: s.status for s in sessions}
        for sid in blocked:
            self._prev[sid] = Status.RUNNING
        return triggered

    def retry(self, run_id: int, sessions: list[Session]) -> tuple[bool, str]:
        run = next((r for r in self.store.list_runs(500) if r.id == run_id), None)
        if not run:
            return False, "运行记录不存在"
        target = next((s for s in sessions if s.id == run.to_session and s.alive), None)
        if target is None:
            rule = next(
                (r for r in (self.cfg.get("orchestrations") or [])
                 if (r.get("name") or f"{r.get('from')} → {r.get('to')}") == run.rule),
                None,
            )
            if rule and rule.get("to"):
                target = next(
                    (s for s in sessions if selector_matches(rule["to"], s) and s.alive), None
                )
        if not target:
            self.store.update_run(run_id, "failed", "目标会话不存在或已结束")
            return False, "目标会话不存在或已结束"
        ok, msg = self.send_fn(target, run.command)
        self.store.update_run(run_id, "sent" if ok else "failed", msg)
        return ok, msg
