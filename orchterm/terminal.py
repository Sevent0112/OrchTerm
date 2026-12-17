from __future__ import annotations

import fcntl
import os
import pty
import signal
import struct
import termios
import threading
import time
import uuid

import pyte

MAX_BUFFER = 200_000


class TerminalSession:
    """一个由 OrchTerm 托管的伪终端会话（类似 tmux window）。"""

    def __init__(self, id: str, name: str, cwd: str, command: list[str], cols: int = 120, rows: int = 32):
        self.id = id
        self.name = name
        self.cwd = cwd
        self.command = command
        self.cols = cols
        self.rows = rows
        self.created_at = time.time()
        self.last_output_at = self.created_at
        self.alive = False
        self.pid: int | None = None
        self.fd: int | None = None
        self.exit_code: int | None = None
        self._buffer = bytearray()
        self._lock = threading.RLock()
        self._screen = pyte.Screen(cols, rows)
        self._stream = pyte.ByteStream(self._screen)
        self._subscribers: list = []
        self._started = threading.Event()

    # ---------- lifecycle ----------

    def start(self) -> None:
        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env.setdefault("LANG", "C.UTF-8")
        env["ORCHTERM_TERM_ID"] = self.id
        env["ORCHTERM_TERM_NAME"] = self.name
        pid, fd = pty.fork()
        if pid == 0:  # child
            try:
                os.chdir(self.cwd)
                os.execvpe(self.command[0], self.command, env)
            except BaseException:
                os._exit(127)
        self.pid = pid
        self.fd = fd
        self.alive = True
        self._set_winsize(self.rows, self.cols)
        self._started.set()
        threading.Thread(target=self._read_loop, name=f"pty-{self.name}", daemon=True).start()

    def _read_loop(self) -> None:
        assert self.fd is not None
        while True:
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                break
            if not data:
                break
            now = time.time()
            with self._lock:
                self.last_output_at = now
                self._buffer.extend(data)
                if len(self._buffer) > MAX_BUFFER:
                    del self._buffer[: len(self._buffer) - MAX_BUFFER]
                try:
                    self._stream.feed(data)
                except Exception:
                    pass
                subscribers = list(self._subscribers)
            for cb in subscribers:
                try:
                    cb(data)
                except Exception:
                    pass
        self._on_exit()

    def _on_exit(self) -> None:
        with self._lock:
            self.alive = False
            fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if self.pid is not None:
            try:
                _, status = os.waitpid(self.pid, os.WNOHANG)
                if status is not None:
                    self.exit_code = os.waitstatus_to_exitcode(status) if status else None
            except (ChildProcessError, OSError):
                pass

    # ---------- io ----------

    def write(self, data: bytes) -> None:
        fd = self.fd
        if not self.alive or fd is None:
            raise RuntimeError("terminal is not running")
        os.write(fd, data)

    def send_text(self, text: str) -> None:
        data = text.replace("\r\n", "\n").replace("\n", "\r")
        if not data.endswith("\r"):
            data += "\r"
        self.write(data.encode())

    def send_keys(self, key: str) -> None:
        mapping = {
            "enter": b"\r", "tab": b"\t", "escape": b"\x1b", "backspace": b"\x7f",
            "up": b"\x1b[A", "down": b"\x1b[B", "right": b"\x1b[C", "left": b"\x1b[D",
            "home": b"\x1b[H", "end": b"\x1b[F", "pageup": b"\x1b[5~", "pagedown": b"\x1b[6~",
            "ctrl-c": b"\x03", "ctrl-d": b"\x04", "ctrl-z": b"\x1a", "ctrl-l": b"\x0c",
            "ctrl-a": b"\x01", "ctrl-e": b"\x05", "ctrl-u": b"\x15", "ctrl-k": b"\x0b",
        }
        if key not in mapping:
            raise ValueError(f"unknown key: {key}")
        self.write(mapping[key])

    def _set_winsize(self, rows: int, cols: int) -> None:
        fd = self.fd
        if fd is None:
            return
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def resize(self, cols: int, rows: int) -> None:
        cols, rows = max(20, min(cols, 400)), max(5, min(rows, 200))
        with self._lock:
            self.cols, self.rows = cols, rows
            try:
                self._screen.resize(rows, cols)
            except Exception:
                pass
        self._set_winsize(rows, cols)
        if self.pid:
            try:
                pgid = os.tcgetpgrp(self.fd) if self.fd is not None else self.pid
                os.killpg(pgid, signal.SIGWINCH)
            except OSError:
                pass

    def foreground_pgid(self) -> int | None:
        fd = self.fd
        if fd is None:
            return None
        try:
            return os.tcgetpgrp(fd)
        except OSError:
            return None

    # ---------- view ----------

    def snapshot(self) -> dict:
        with self._lock:
            lines = list(self._screen.display)
            x, y = self._screen.cursor.x, self._screen.cursor.y
            return {"lines": lines, "cursor": [x, y], "cols": self.cols, "rows": self.rows, "alive": self.alive}

    def replay(self) -> bytes:
        with self._lock:
            return bytes(self._buffer)

    def subscribe(self, cb) -> None:
        with self._lock:
            self._subscribers.append(cb)

    def unsubscribe(self, cb) -> None:
        with self._lock:
            if cb in self._subscribers:
                self._subscribers.remove(cb)

    def kill(self, sig: int = signal.SIGTERM) -> None:
        if self.pid is None:
            return
        try:
            os.killpg(self.pid, sig)
        except OSError:
            try:
                os.kill(self.pid, sig)
            except OSError:
                pass
        if sig != signal.SIGKILL:
            def _hard_kill():
                time.sleep(1.5)
                if self.alive:
                    try:
                        os.killpg(self.pid, signal.SIGKILL)
                    except OSError:
                        pass
            threading.Thread(target=_hard_kill, daemon=True).start()

    def to_dict(self) -> dict:
        return {
            "id": self.id, "name": self.name, "cwd": self.cwd, "command": self.command,
            "cols": self.cols, "rows": self.rows, "created_at": self.created_at,
            "last_output_at": self.last_output_at, "alive": self.alive, "pid": self.pid,
        }


class TerminalManager:
    def __init__(self, store=None):
        self.store = store
        self._terms: dict[str, TerminalSession] = {}
        self._lock = threading.RLock()

    def create(self, name: str | None = None, cwd: str | None = None,
               command: list[str] | None = None, cols: int = 120, rows: int = 32) -> TerminalSession:
        cwd = os.path.abspath(os.path.expanduser(cwd or os.getcwd()))
        if not os.path.isdir(cwd):
            raise ValueError(f"目录不存在: {cwd}")
        if command is None:
            shell = os.environ.get("SHELL") or "/bin/bash"
            command = [shell, "-i"]
        with self._lock:
            if name:
                if any(t.name == name for t in self._terms.values() if t.alive):
                    raise ValueError(f"终端名称已存在: {name}")
            else:
                i = 1
                while f"term-{i}" in {t.name for t in self._terms.values()}:
                    i += 1
                name = f"term-{i}"
            term = TerminalSession(uuid.uuid4().hex[:8], name, cwd, command, cols=cols, rows=rows)
            self._terms[term.id] = term
        term.start()
        if self.store:
            self.store.save_terminal(term)
        return term

    def get(self, target: str) -> TerminalSession | None:
        with self._lock:
            if target in self._terms:
                return self._terms[target]
            for t in self._terms.values():
                if t.name == target and t.alive:
                    return t
            for t in self._terms.values():
                if t.alive and (t.name.startswith(target) or t.id.startswith(target)):
                    return t
        return None

    def list(self) -> list[TerminalSession]:
        with self._lock:
            return sorted(self._terms.values(), key=lambda t: t.created_at)

    def kill(self, target: str) -> tuple[bool, str]:
        t = self.get(target)
        if not t:
            return False, "终端不存在"
        if not t.alive:
            return False, "终端已结束"
        t.kill()
        return True, "终端已终止"
