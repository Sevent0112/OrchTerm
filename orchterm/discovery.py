from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import psutil

from .config import home_dir
from .models import Session, Status

VALID_REPORT_STATUSES = {s.value for s in Status}


class AgentMatcher:
    def __init__(self, rules: list[dict]):
        self.rules = [(r["type"], [re.compile(p) for p in r.get("patterns", [])]) for r in rules]

    def match(self, name: str, cmdline: list[str]) -> list[str]:
        tokens = [name] + cmdline
        blob = " ".join(cmdline)
        out = []
        for agent_type, patterns in self.rules:
            if any(p.search(blob) or any(p.search(t) for t in tokens) for p in patterns):
                out.append(agent_type)
        return out


@dataclass
class _Candidate:
    agent_type: str
    pid: int
    pgid: int | None
    tty: str | None
    started_at: float
    cwd: str
    cpu: float
    ancestors: list[int]


def _getpgid(pid: int) -> int | None:
    if not hasattr(os, "getpgid"):
        return None
    try:
        return os.getpgid(pid)
    except OSError:
        return None


def _proc_candidate(proc: psutil.Process, agent_type: str, with_ancestors: bool = True) -> _Candidate | None:
    try:
        info = proc.as_dict(attrs=["pid", "name", "cmdline", "create_time", "status"])
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None
    if info.get("status") == psutil.STATUS_ZOMBIE:
        return None
    try:
        tty = proc.terminal()
    except Exception:
        tty = None
    pgid = _getpgid(info["pid"])
    try:
        cwd = proc.cwd()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        cwd = ""
    ancestors: list[int] = []
    if with_ancestors:
        try:
            ancestors = [p.pid for p in proc.parents()]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    try:
        t = proc.cpu_times()
        cpu = t.user + t.system
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        cpu = 0.0
    return _Candidate(agent_type, info["pid"], pgid, tty or None,
                      info.get("create_time") or time.time(), cwd, cpu, ancestors)


def _tty_foreground_pgid(tty: str) -> int | None:
    if not hasattr(os, "tcgetpgrp"):
        return None
    path = tty if tty.startswith("/") else f"/dev/{tty}"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOCTTY)
    except OSError:
        return None
    try:
        return os.tcgetpgrp(fd)
    except OSError:
        return None
    finally:
        os.close(fd)


def _group_ttys(cands: list[_Candidate]) -> list[list[_Candidate]]:
    fg_cache: dict[str, int | None] = {}
    groups: dict[tuple, list[_Candidate]] = {}
    for c in cands:
        if not c.tty:
            continue
        if c.tty not in fg_cache:
            fg_cache[c.tty] = _tty_foreground_pgid(c.tty)
        fg = fg_cache[c.tty]
        if fg is not None and c.pgid is not None and c.pgid != fg:
            continue
        groups.setdefault((c.tty, fg if fg is not None else c.pgid), []).append(c)
    return list(groups.values())


def _scan_external(matcher: AgentMatcher, exclude_roots: set[int], exclude_pids: set[int]) -> list[list[_Candidate]]:
    me = os.getpid()
    cands: list[_Candidate] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline", "status"]):
        try:
            pid = proc.info["pid"]
            if pid in exclude_pids or proc.info.get("status") == psutil.STATUS_ZOMBIE:
                continue
            cmdline = proc.info.get("cmdline") or []
            if not cmdline:
                continue
            types = matcher.match(proc.info.get("name") or "", cmdline)
            if not types:
                continue
            if pid == me or any(a == me for a in [p.pid for p in proc.parents()]):
                continue
            cand = _proc_candidate(proc, types[0], with_ancestors=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if cand is None:
            continue
        if any(a in exclude_roots for a in cand.ancestors):
            continue
        if any(a in exclude_pids for a in cand.ancestors):
            continue
        for t in types:
            cands.append(_Candidate(t, cand.pid, cand.pgid, cand.tty, cand.started_at, cand.cwd, cand.cpu, cand.ancestors))

    fg_groups = _group_ttys([c for c in cands if c.tty])
    notty = [c for c in cands if not c.tty]
    notty_pids = {c.pid for c in notty}
    ngroups: dict[int, list[_Candidate]] = {}
    for c in notty:
        if any(a in notty_pids for a in c.ancestors):
            continue
        ngroups.setdefault(c.pgid if c.pgid is not None else c.pid, []).append(c)
    return fg_groups + list(ngroups.values())


def _agent_record(group: list[_Candidate]) -> dict:
    leader = min(group, key=lambda c: c.started_at)
    types = sorted({c.agent_type for c in group})
    started = min(c.started_at for c in group)
    return {
        "agent_type": types[0] if len(types) == 1 else "未知",
        "detail": "" if len(types) == 1 else f"多个候选: {', '.join(types)}",
        "pid": leader.pid,
        "pgid": leader.pgid,
        "started_at": started,
        "cwd": next((c.cwd for c in group if c.cwd), ""),
    }


def _own_terminal_records(terminals: list, matcher: AgentMatcher) -> tuple[list[dict], set[int]]:
    records: list[dict] = []
    roots: set[int] = set()
    for term in terminals:
        if not getattr(term, "alive", False) or not term.pid:
            continue
        roots.add(term.pid)
        try:
            root = psutil.Process(term.pid)
            procs = [root] + root.children(recursive=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        fg = None
        try:
            fg = term.foreground_pgid()
        except Exception:
            pass
        matched: list[_Candidate] = []
        for proc in procs:
            try:
                info = proc.as_dict(attrs=["pid", "name", "cmdline", "status"])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if info.get("status") == psutil.STATUS_ZOMBIE:
                continue
            types = matcher.match(info.get("name") or "", info.get("cmdline") or [])
            if not types:
                continue
            cand = _proc_candidate(proc, types[0], with_ancestors=False)
            if cand is None:
                continue
            for t in types:
                matched.append(_Candidate(t, cand.pid, cand.pgid, None, cand.started_at, cand.cwd, cand.cpu, []))
        if not matched:
            continue
        fg_matched = [c for c in matched if fg is None or c.pgid == fg]
        use = fg_matched or matched
        rec = _agent_record(use)
        rec.update({
            "id": f"term:{term.id}:{rec['pid']}:{int(rec['started_at'])}",
            "location": f"终端 {term.name}",
            "tty": None,
            "backend": "term",
            "term_id": term.id,
            "terminal_name": term.name,
            "output_at": getattr(term, "last_output_at", 0.0),
        })
        records.append(rec)
    return records, roots


def _external_records(groups: list[list[_Candidate]]) -> list[dict]:
    records = []
    for group in groups:
        rec = _agent_record(group)
        if rec["pid"] in {r["pid"] for r in records}:
            continue
        tty = group[0].tty
        if tty:
            sid = f"tty:{tty}:{rec['pid']}:{int(rec['started_at'])}"
            location = tty if tty.startswith("/dev/") else f"/dev/{tty}"
            backend = "tty"
        else:
            sid = f"pid:{rec['pid']}:{int(rec['started_at'])}"
            location = "无终端"
            backend = "none"
        rec.update({"id": sid, "location": location, "tty": tty, "backend": backend,
                    "term_id": "", "terminal_name": "", "output_at": 0.0})
        records.append(rec)
    return records


def _tree_cpu(pid: int) -> float:
    try:
        root = psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0.0
    procs = [root]
    try:
        procs.extend(root.children(recursive=True))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    total = 0.0
    for p in procs:
        try:
            t = p.cpu_times()
            total += t.user + t.system
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return total


# ---------- active status reports ----------

def reports_dir() -> Path:
    return home_dir() / "runtime" / "reports"


def write_report(status: str, detail: str = "", session_id: str = "", pid: int | None = None,
                 tty: str | None = None, now: float | None = None) -> Path:
    if status not in VALID_REPORT_STATUSES:
        raise ValueError(f"invalid status: {status}")
    d = reports_dir()
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{int((now or time.time()) * 1000)}-{uuid.uuid4().hex[:8]}.json"
    path.write_text(json.dumps({
        "status": status, "detail": detail or "", "session_id": session_id or "",
        "pid": pid, "tty": tty or "", "ts": now if now is not None else time.time(),
    }), encoding="utf-8")
    return path


def read_reports(ttl: float, now: float) -> list[dict]:
    d = reports_dir()
    if not d.exists():
        return []
    out = []
    for path in d.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if now - float(data.get("ts", 0)) > ttl:
            try:
                path.unlink()
            except OSError:
                pass
            continue
        if data.get("status") in VALID_REPORT_STATUSES:
            out.append(data)
    return out


def _match_report(sess: Session, reports: list[dict]) -> dict | None:
    best = None
    for r in reports:
        if r.get("session_id") and r["session_id"] == sess.id:
            best = r
        elif r.get("pid") and sess.pid and int(r["pid"]) == sess.pid:
            best = r
        elif r.get("tty") and sess.tty and str(r["tty"]).replace("/dev/", "") == sess.tty.replace("/dev/", ""):
            best = r
    return best


class Tracker:
    """发现 Agent 会话：OrchTerm 自托管终端内的进程 + 外部已运行的 Agent 进程。"""

    def __init__(self, cfg: dict, now_fn=time.time):
        self.cfg = cfg
        self.now_fn = now_fn
        self.matcher = AgentMatcher(cfg.get("agent_rules") or [])
        self._sessions: dict[str, Session] = {}
        self._runtime: dict[str, dict] = {}

    def poll(self, terminals: list | None = None) -> list[Session]:
        now = self.now_fn()
        cfg = self.cfg
        idle = float(cfg.get("idle_threshold_seconds", 3.0))
        ttl = float(cfg.get("report_ttl_seconds", 10.0))
        retention = float(cfg.get("retention_minutes", 60)) * 60

        terminals = terminals or []
        own_records, own_roots = _own_terminal_records(terminals, self.matcher)
        ext_groups = _scan_external(self.matcher, own_roots, {t.pid for t in terminals if t.pid})
        records = own_records + _external_records(ext_groups)

        live_ids: set[str] = set()
        reports = read_reports(ttl, now)

        for rec in records:
            sid = rec["id"]
            live_ids.add(sid)
            prev = self._sessions.get(sid)
            rt = self._runtime.setdefault(sid, {})
            cpu = _tree_cpu(rec["pid"])
            output_at = float(rec.get("output_at") or 0.0)

            if prev is None:
                sess = Session(
                    id=sid, agent_type=rec["agent_type"], cwd=rec["cwd"], location=rec["location"],
                    pid=rec["pid"], pgid=rec["pgid"], tty=rec["tty"], started_at=rec["started_at"],
                    last_activity=now, status=Status.RUNNING, backend=rec["backend"],
                    detail=rec["detail"], term_id=rec["term_id"], terminal_name=rec["terminal_name"],
                )
                self._sessions[sid] = sess
                rt.update(cpu=cpu, last_active=now, output_at=output_at)
            else:
                active = cpu > rt.get("cpu", 0.0) + 0.02 or output_at > rt.get("output_at", 0.0)
                prev.agent_type, prev.cwd, prev.location = rec["agent_type"], rec["cwd"], rec["location"]
                prev.pid, prev.pgid, prev.tty = rec["pid"], rec["pgid"], rec["tty"]
                prev.backend, prev.detail = rec["backend"], rec["detail"]
                prev.term_id, prev.terminal_name = rec["term_id"], rec["terminal_name"]
                if active:
                    rt["last_active"] = now
                    prev.last_activity = now
                    prev.status = Status.RUNNING
                elif now - rt.get("last_active", now) >= idle:
                    prev.status = Status.WAITING
                rt["cpu"] = cpu
                rt["output_at"] = output_at

            report = _match_report(self._sessions[sid], reports)
            if report:
                s = self._sessions[sid]
                s.status = Status(report["status"])
                s.reported = True
                s.detail = report.get("detail") or s.detail
            else:
                self._sessions[sid].reported = False

        for sid, sess in self._sessions.items():
            if sid in live_ids or not sess.alive:
                continue
            sess.alive = False
            sess.reported = False
            sess.status = Status.COMPLETED
            self._runtime.pop(sid, None)

        stale = [sid for sid, s in self._sessions.items()
                 if not s.alive and now - s.last_activity > retention]
        for sid in stale:
            del self._sessions[sid]

        return list(self._sessions.values())
