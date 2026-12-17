from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum


class Status(str, Enum):
    RUNNING = "running"
    WAITING = "waiting"
    COMPLETED = "completed"
    ERROR = "error"

    @property
    def label(self) -> str:
        return {
            "running": "运行中",
            "waiting": "等待输入",
            "completed": "已完成",
            "error": "异常",
        }[self.value]


STATUS_ORDER = [Status.RUNNING, Status.WAITING, Status.COMPLETED, Status.ERROR]


@dataclass
class Session:
    id: str
    agent_type: str
    cwd: str
    location: str
    pid: int | None
    pgid: int | None
    tty: str | None
    started_at: float
    last_activity: float
    status: Status
    backend: str = "none"  # term | tty | none
    reported: bool = False
    alive: bool = True
    label: str = ""
    ignored: bool = False
    group: str = ""
    detail: str = ""
    term_id: str = ""
    terminal_name: str = ""

    @property
    def display_name(self) -> str:
        return self.label or self.cwd.rstrip("/").split("/")[-1] or self.cwd or self.agent_type

    @property
    def source_label(self) -> str:
        return "上报" if self.reported else "推断"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status.value
        d["status_label"] = self.status.label
        d["display_name"] = self.display_name
        d["source_label"] = self.source_label
        return d


@dataclass
class OrchestrationRule:
    name: str
    from_selector: str
    to_selector: str
    send: str
    wait_for: list[str] = field(default_factory=list)


@dataclass
class OrchestrationRun:
    id: int
    rule: str
    from_session: str
    to_session: str
    command: str
    status: str  # sent | failed
    ts: float
    detail: str = ""
