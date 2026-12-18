from __future__ import annotations

import os
import signal
import struct
import threading
import time
import uuid

import pyte

IS_WINDOWS = os.name == "nt"
if not IS_WINDOWS:
    import fcntl
    import pty
    import termios

MAX_BUFFER = 200_000
HISTORY_LINES = 2000

FLAG_BOLD = 1
FLAG_UNDERLINE = 2
FLAG_REVERSE = 4
FLAG_ITALIC = 8
FLAG_STRIKE = 16

KEYS = {
    "enter": b"\r", "tab": b"\t", "escape": b"\x1b", "backspace": b"\x7f",
    "delete": b"\x1b[3~", "insert": b"\x1b[2~", "shift-tab": b"\x1b[Z",
    "up": b"\x1b[A", "down": b"\x1b[B", "right": b"\x1b[C", "left": b"\x1b[D",
    "home": b"\x1b[H", "end": b"\x1b[F", "pageup": b"\x1b[5~", "pagedown": b"\x1b[6~",
    "ctrl-up": b"\x1b[1;5A", "ctrl-down": b"\x1b[1;5B", "ctrl-right": b"\x1b[1;5C",
    "ctrl-left": b"\x1b[1;5D", "ctrl-home": b"\x1b[1;5H", "ctrl-end": b"\x1b[1;5F",
    "f1": b"\x1bOP", "f2": b"\x1bOQ", "f3": b"\x1bOR", "f4": b"\x1bOS",
    "f5": b"\x1b[15~", "f6": b"\x1b[17~", "f7": b"\x1b[18~", "f8": b"\x1b[19~",
    "f9": b"\x1b[20~", "f10": b"\x1b[21~", "f11": b"\x1b[23~", "f12": b"\x1b[24~",
    "ctrl-c": b"\x03", "ctrl-d": b"\x04", "ctrl-z": b"\x1a", "ctrl-l": b"\x0c",
    "ctrl-a": b"\x01", "ctrl-e": b"\x05", "ctrl-u": b"\x15", "ctrl-k": b"\x0b",
    "ctrl-b": b"\x02", "ctrl-f": b"\x06", "ctrl-n": b"\x0e", "ctrl-p": b"\x10",
    "ctrl-r": b"\x12", "ctrl-s": b"\x13", "ctrl-t": b"\x14", "ctrl-w": b"\x17",
    "ctrl-x": b"\x18", "ctrl-y": b"\x19", "ctrl-g": b"\x07", "ctrl-o": b"\x0f",
}


def _line_runs(line: dict, cols: int) -> list[list]:
    """把一行 pyte 单元格压缩成带样式的文本段：[text, fg, bg, flags]。"""
    runs: list[list] = []
    cur = None
    for x in range(cols):
        ch = line.get(x) if hasattr(line, "get") else None
        if ch is None:
            data, fg, bg, flags = " ", "default", "default", 0
        else:
            data = ch.data
            if data == "":
                continue  # 宽字符的占位格
            fg, bg = ch.fg, ch.bg
            flags = ((FLAG_BOLD if ch.bold else 0) | (FLAG_UNDERLINE if ch.underscore else 0)
                     | (FLAG_REVERSE if ch.reverse else 0) | (FLAG_ITALIC if ch.italics else 0)
                     | (FLAG_STRIKE if getattr(ch, "strikethrough", False) else 0))
        key = (fg, bg, flags)
        if cur is not None and cur[1:] == list(key):
            cur[0] += data
        else:
            cur = [data, fg, bg, flags]
            runs.append(cur)
    # 去掉行尾空白
    while runs and runs[-1][0].strip() == "" and runs[-1][1] == "default" and runs[-1][2] == "default" and runs[-1][3] == 0:
        runs.pop()
    if runs and runs[-1][0].rstrip(" ") == "":
        runs[-1][0] = runs[-1][0].rstrip(" ")
        if not runs[-1][0] and len(runs[-1]) == 4 and runs[-1][1:] == ["default", "default", 0]:
            runs.pop()
    elif runs:
        runs[-1][0] = runs[-1][0].rstrip(" ")
    return runs


# ---------- pty backends ----------

class _PosixPty:
    def __init__(self):
        self.pid: int | None = None
        self.fd: int | None = None

    def spawn(self, command: list[str], cwd: str, env: dict, rows: int, cols: int) -> int:
        pid, fd = pty.fork()
        if pid == 0:  # child
            try:
                os.chdir(cwd)
                os.execvpe(command[0], command, env)
            except BaseException:
                os._exit(127)
        self.pid, self.fd = pid, fd
        self.resize(rows, cols)
        return pid

    def read(self, n: int) -> bytes:
        if self.fd is None:
            raise OSError("closed")
        return os.read(self.fd, n)

    def write(self, data: bytes) -> None:
        fd = self.fd
        if fd is None:
            raise RuntimeError("terminal is not running")
        os.write(fd, data)

    def resize(self, rows: int, cols: int) -> None:
        fd = self.fd
        if fd is None:
            return
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            return
        try:
            os.killpg(os.tcgetpgrp(fd), signal.SIGWINCH)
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

    def close(self) -> None:
        fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def kill(self, sig: int) -> None:
        if self.pid is None:
            return
        try:
            os.killpg(self.pid, sig)
        except OSError:
            try:
                os.kill(self.pid, sig)
            except OSError:
                pass

    def exit_status(self) -> int | None:
        if self.pid is None:
            return None
        try:
            wpid, status = os.waitpid(self.pid, os.WNOHANG)
        except (ChildProcessError, OSError):
            return None
        if not wpid:
            return None
        return os.waitstatus_to_exitcode(status)


class _WindowsPty:
    """基于 pywinpty（ConPTY）的 Windows 后端。"""

    def __init__(self):
        self.proc = None
        self.pid: int | None = None
        self._closed = False

    def spawn(self, command: list[str], cwd: str, env: dict, rows: int, cols: int) -> int:
        try:
            from winpty import PtyProcess
        except ImportError as e:
            raise RuntimeError("Windows 终端需要安装 pywinpty：pip install pywinpty") from e
        env = {str(k): str(v) for k, v in env.items()}
        self.proc = PtyProcess.spawn(command, cwd=cwd, env=env, dimensions=(rows, cols))
        self.pid = self.proc.pid
        return self.pid

    def read(self, n: int) -> bytes:
        if self.proc is None or self._closed:
            raise OSError("closed")
        try:
            data = self.proc.read(n)
        except EOFError:
            raise
        except Exception as e:
            raise OSError(str(e)) from e
        if data in ("", b""):
            raise EOFError
        return data.encode("utf-8") if isinstance(data, str) else data

    def write(self, data: bytes) -> None:
        if self.proc is None or self._closed:
            raise RuntimeError("terminal is not running")
        self.proc.write(data.decode("utf-8", errors="replace"))

    def resize(self, rows: int, cols: int) -> None:
        if self.proc is None or self._closed:
            return
        try:
            self.proc.setwinsize(rows, cols)
        except Exception:
            pass

    def foreground_pgid(self) -> int | None:
        return None

    def close(self) -> None:
        self._closed = True

    def kill(self, sig: int) -> None:
        if self.proc is None:
            return
        try:
            self.proc.terminate(force=False)
        except Exception:
            pass
        try:
            if self.proc.isalive():
                self.proc.terminate(force=True)
        except Exception:
            pass

    def exit_status(self) -> int | None:
        if self.proc is None:
            return None
        try:
            if self.proc.isalive():
                return None
            return self.proc.exitstatus
        except Exception:
            return None


# ---------- terminal session ----------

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
        self.exit_code: int | None = None
        self._pty = _WindowsPty() if IS_WINDOWS else _PosixPty()
        self._buffer = bytearray()
        self._lock = threading.RLock()
        self._screen = pyte.HistoryScreen(cols, rows, history=HISTORY_LINES, ratio=0.5)
        self._stream = pyte.ByteStream(self._screen)
        self._subscribers: list = []

    # ---------- lifecycle ----------

    def start(self) -> None:
        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env.setdefault("LANG", "C.UTF-8")
        env["COLORTERM"] = "truecolor"
        env["ORCHTERM_TERM_ID"] = self.id
        env["ORCHTERM_TERM_NAME"] = self.name
        self.pid = self._pty.spawn(self.command, self.cwd, env, self.rows, self.cols)
        self.alive = True
        threading.Thread(target=self._read_loop, name=f"pty-{self.name}", daemon=True).start()

    def _read_loop(self) -> None:
        while True:
            try:
                data = self._pty.read(65536)
            except (OSError, EOFError, ValueError):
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
            subscribers = list(self._subscribers)
        self._pty.close()
        self.exit_code = self._pty.exit_status()
        if self.exit_code is None and not IS_WINDOWS and self.pid is not None:
            try:
                wpid, status = os.waitpid(self.pid, 0)
                if wpid:
                    self.exit_code = os.waitstatus_to_exitcode(status)
            except (ChildProcessError, OSError):
                pass
        for cb in subscribers:
            try:
                cb(b"")  # 空数据表示终端已结束
            except Exception:
                pass

    # ---------- io ----------

    def write(self, data: bytes) -> None:
        if not self.alive:
            raise RuntimeError("terminal is not running")
        self._pty.write(data)

    def send_text(self, text: str) -> None:
        data = text.replace("\r\n", "\n").replace("\n", "\r")
        if not data.endswith("\r"):
            data += "\r"
        self.write(data.encode())

    def send_keys(self, key: str) -> None:
        if key in KEYS:
            self.write(KEYS[key])
            return
        if key.startswith("ctrl-") and len(key) == 6 and key[5].isalpha():
            self.write(bytes([ord(key[5].lower()) & 0x1F]))
            return
        raise ValueError(f"unknown key: {key}")

    def paste_text(self, text: str) -> None:
        data = text.replace("\r\n", "\n").replace("\n", "\r").encode()
        with self._lock:
            bracketed = 2004 in self._screen.mode
        if bracketed:
            data = b"\x1b[200~" + data + b"\x1b[201~"
        self.write(data)

    def resize(self, cols: int, rows: int) -> None:
        cols, rows = max(20, min(cols, 400)), max(5, min(rows, 200))
        with self._lock:
            if cols == self.cols and rows == self.rows:
                return
            self.cols, self.rows = cols, rows
            try:
                self._screen.resize(rows, cols)
            except Exception:
                pass
        self._pty.resize(rows, cols)

    def foreground_pgid(self) -> int | None:
        return self._pty.foreground_pgid()

    # ---------- view ----------

    def snapshot(self, scroll: int = 0) -> dict:
        """返回屏幕快照。scroll>0 时向上回看 scroll 行历史。"""
        with self._lock:
            screen = self._screen
            top = list(screen.history.top)
            max_scroll = len(top)
            scroll = max(0, min(int(scroll), max_scroll))
            start = len(top) - scroll
            rich: list[list[list]] = []
            plain: list[str] = []
            for i in range(start, start + self.rows):
                if i < 0:
                    line = None
                elif i < len(top):
                    line = top[i]
                elif i - len(top) < self.rows:
                    line = screen.buffer[i - len(top)]
                else:
                    line = None
                runs = _line_runs(line, self.cols) if line is not None else []
                rich.append(runs)
                plain.append("".join(r[0] for r in runs))
            cx, cy = screen.cursor.x, screen.cursor.y
            cursor = [cx, cy] if scroll == 0 else [-1, -1]
            return {
                "lines": plain, "rich": rich, "cursor": cursor,
                "cols": self.cols, "rows": self.rows, "alive": self.alive,
                "title": getattr(screen, "title", "") or "",
                "scroll": scroll, "max_scroll": max_scroll,
            }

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
        self._pty.kill(sig)
        if sig != signal.SIGKILL:
            def _hard_kill():
                time.sleep(1.5)
                if self.alive:
                    self._pty.kill(signal.SIGKILL)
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
        import shutil

        cwd = os.path.abspath(os.path.expanduser(cwd or os.getcwd()))
        if not os.path.isdir(cwd):
            raise ValueError(f"目录不存在: {cwd}")
        if command is None:
            if IS_WINDOWS:
                shell = shutil.which("pwsh") or shutil.which("powershell.exe")
                command = [shell, "-NoLogo"] if shell else [os.environ.get("COMSPEC", "cmd.exe")]
            else:
                command = [os.environ.get("SHELL") or "/bin/bash", "-i"]
        exe = command[0]
        resolved = shutil.which(exe)
        if not os.path.isabs(exe) and resolved is None:
            raise ValueError(f"找不到命令: {exe}")
        if os.path.isabs(exe) and not os.path.exists(exe):
            raise ValueError(f"找不到命令: {exe}")
        if IS_WINDOWS and resolved and not os.path.isabs(exe):
            command = [resolved] + list(command[1:])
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
