from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from .config import home_dir
from .models import OrchestrationRun, Session, Status

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    agent_type TEXT NOT NULL,
    cwd TEXT NOT NULL,
    location TEXT NOT NULL,
    pid INTEGER,
    pgid INTEGER,
    tty TEXT,
    started_at REAL NOT NULL,
    last_activity REAL NOT NULL,
    status TEXT NOT NULL,
    backend TEXT NOT NULL DEFAULT 'none',
    reported INTEGER NOT NULL DEFAULT 0,
    alive INTEGER NOT NULL DEFAULT 1,
    label TEXT NOT NULL DEFAULT '',
    ignored INTEGER NOT NULL DEFAULT 0,
    grp TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    term_id TEXT NOT NULL DEFAULT '',
    terminal_name TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS terminals (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    cwd TEXT NOT NULL,
    command TEXT NOT NULL,
    created_at REAL NOT NULL,
    alive INTEGER NOT NULL DEFAULT 1,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS status_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL,
    source TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS command_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    command TEXT NOT NULL,
    source TEXT NOT NULL,
    ok INTEGER NOT NULL,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS groups (
    name TEXT PRIMARY KEY,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS orchestration_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule TEXT NOT NULL,
    from_session TEXT NOT NULL,
    to_session TEXT NOT NULL,
    command TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

SESSION_COLUMNS = [
    "id", "agent_type", "cwd", "location", "pid", "pgid", "tty", "started_at", "last_activity",
    "status", "backend", "reported", "alive", "label", "ignored", "grp", "detail",
    "term_id", "terminal_name",
]


class Store:
    def __init__(self, path: Path | None = None):
        self.path = path or (home_dir() / "orchterm.db")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._migrate()
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            self._db.commit()

    def _migrate(self) -> None:
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(sessions)")}
        if cols and "term_id" not in cols:
            # 旧版（tmux 版）会话表结构与新版本不兼容，元数据可丢弃
            self._db.execute("DROP TABLE sessions")
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---- sessions ----

    def _row_to_session(self, row: sqlite3.Row) -> Session:
        return Session(
            id=row["id"], agent_type=row["agent_type"], cwd=row["cwd"], location=row["location"],
            pid=row["pid"], pgid=row["pgid"], tty=row["tty"], started_at=row["started_at"],
            last_activity=row["last_activity"], status=Status(row["status"]), backend=row["backend"],
            reported=bool(row["reported"]), alive=bool(row["alive"]), label=row["label"],
            ignored=bool(row["ignored"]), group=row["grp"], detail=row["detail"],
            term_id=row["term_id"], terminal_name=row["terminal_name"],
        )

    def load_sessions(self) -> list[Session]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM sessions").fetchall()
        return [self._row_to_session(r) for r in rows]

    def get_session(self, session_id: str) -> Session | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        return self._row_to_session(row) if row else None

    def save_sessions(self, sessions: list[Session], now: float | None = None) -> None:
        now = now or time.time()
        with self._lock:
            for s in sessions:
                self._db.execute(
                    """INSERT INTO sessions (id, agent_type, cwd, location, pid, pgid, tty,
                        started_at, last_activity, status, backend, reported, alive,
                        label, ignored, grp, detail, term_id, terminal_name, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET
                        agent_type=excluded.agent_type, cwd=excluded.cwd, location=excluded.location,
                        pid=excluded.pid, pgid=excluded.pgid, tty=excluded.tty,
                        started_at=excluded.started_at, last_activity=excluded.last_activity,
                        status=excluded.status, backend=excluded.backend, reported=excluded.reported,
                        alive=excluded.alive, label=excluded.label, ignored=excluded.ignored,
                        grp=excluded.grp, detail=excluded.detail, term_id=excluded.term_id,
                        terminal_name=excluded.terminal_name, updated_at=excluded.updated_at""",
                    (
                        s.id, s.agent_type, s.cwd, s.location, s.pid, s.pgid, s.tty,
                        s.started_at, s.last_activity, s.status.value, s.backend,
                        int(s.reported), int(s.alive), s.label, int(s.ignored), s.group,
                        s.detail, s.term_id, s.terminal_name, now,
                    ),
                )
            self._db.commit()

    def set_label(self, session_id: str, label: str) -> None:
        with self._lock:
            self._db.execute("UPDATE sessions SET label=? WHERE id=?", (label, session_id))
            self._db.commit()

    def set_ignored(self, session_id: str, ignored: bool) -> None:
        with self._lock:
            self._db.execute("UPDATE sessions SET ignored=? WHERE id=?", (int(ignored), session_id))
            self._db.commit()

    def set_group(self, session_id: str, group: str) -> None:
        with self._lock:
            self._db.execute("UPDATE sessions SET grp=? WHERE id=?", (group, session_id))
            self._db.commit()

    def delete_sessions(self, ids: list[str]) -> None:
        with self._lock:
            self._db.executemany("DELETE FROM sessions WHERE id=?", [(i,) for i in ids])
            self._db.commit()

    def prune_dead(self, cutoff: float) -> None:
        with self._lock:
            self._db.execute("DELETE FROM sessions WHERE alive=0 AND last_activity < ?", (cutoff,))
            self._db.commit()

    # ---- terminals ----

    def save_terminal(self, term) -> None:
        with self._lock:
            self._db.execute(
                """INSERT INTO terminals (id, name, cwd, command, created_at, alive, updated_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name, cwd=excluded.cwd,
                    command=excluded.command, alive=excluded.alive, updated_at=excluded.updated_at""",
                (term.id, term.name, term.cwd, json.dumps(term.command), term.created_at,
                 int(term.alive), time.time()),
            )
            self._db.commit()

    def list_terminals(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM terminals ORDER BY created_at").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["command"] = json.loads(d["command"])
            d["alive"] = bool(d["alive"])
            out.append(d)
        return out

    def mark_terminals_dead(self) -> None:
        with self._lock:
            self._db.execute("UPDATE terminals SET alive=0, updated_at=?", (time.time(),))
            self._db.commit()

    # ---- history ----

    def add_status_history(self, session_id: str, status: Status, source: str, ts: float) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO status_history (session_id, status, source, ts) VALUES (?,?,?,?)",
                (session_id, status.value, source, ts),
            )
            self._db.commit()

    def status_history(self, session_id: str | None = None, limit: int = 200) -> list[dict]:
        q = "SELECT * FROM status_history"
        args: tuple = ()
        if session_id:
            q += " WHERE session_id=?"
            args = (session_id,)
        q += " ORDER BY ts DESC, id DESC LIMIT ?"
        args += (limit,)
        with self._lock:
            rows = self._db.execute(q, args).fetchall()
        return [dict(r) for r in rows]

    def add_command_history(self, session_id: str, command: str, source: str, ok: bool, ts: float) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO command_history (session_id, command, source, ok, ts) VALUES (?,?,?,?,?)",
                (session_id, command, source, int(ok), ts),
            )
            self._db.commit()

    def command_history(self, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM command_history ORDER BY ts DESC, id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- groups ----

    def create_group(self, name: str) -> None:
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO groups (name, created_at) VALUES (?,?)", (name, time.time()))
            self._db.commit()

    def list_groups(self) -> list[str]:
        with self._lock:
            rows = self._db.execute("SELECT name FROM groups ORDER BY created_at").fetchall()
        return [r["name"] for r in rows]

    def delete_group(self, name: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM groups WHERE name=?", (name,))
            self._db.execute("UPDATE sessions SET grp='' WHERE grp=?", (name,))
            self._db.commit()

    # ---- orchestration runs ----

    def add_run(self, rule: str, from_session: str, to_session: str, command: str, status: str, detail: str = "") -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO orchestration_runs (rule, from_session, to_session, command, status, detail, ts) VALUES (?,?,?,?,?,?,?)",
                (rule, from_session, to_session, command, status, detail, time.time()),
            )
            self._db.commit()
            return int(cur.lastrowid)

    def update_run(self, run_id: int, status: str, detail: str = "") -> None:
        with self._lock:
            self._db.execute("UPDATE orchestration_runs SET status=?, detail=? WHERE id=?", (status, detail, run_id))
            self._db.commit()

    def list_runs(self, limit: int = 100) -> list[OrchestrationRun]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM orchestration_runs ORDER BY ts DESC, id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [OrchestrationRun(**dict(r)) for r in rows]

    # ---- kv ----

    def get_kv(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_kv(self, key: str, value: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO kv (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self._db.commit()

    # ---- export ----

    def export_sessions(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM sessions ORDER BY last_activity DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["reported"] = bool(d["reported"])
            d["alive"] = bool(d["alive"])
            d["ignored"] = bool(d["ignored"])
            d["status_label"] = Status(d["status"]).label
            out.append(d)
        return out

    def export_history(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM status_history ORDER BY ts").fetchall()
        return [dict(r) for r in rows]

    def export_commands(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM command_history ORDER BY ts").fetchall()
        return [dict(r) for r in rows]


def export_json(path: Path, sessions: list[dict], history: list[dict], commands: list[dict]) -> None:
    path.write_text(
        json.dumps({"sessions": sessions, "status_history": history, "commands": commands},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def export_csv(path: Path, rows: list[dict]) -> None:
    import csv

    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
