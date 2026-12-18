from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

if os.name != "nt":
    import termios
    import tty

import httpx
import psutil

from . import __version__
from .config import ensure_config, home_dir, load_config
from .discovery import AgentMatcher, write_report
from .models import Status
from .store import Store, export_csv, export_json


def base_url(cfg: dict) -> str:
    return f"http://{cfg.get('host', '127.0.0.1')}:{cfg.get('port', 8787)}"


def _api(cfg: dict, method: str, path: str, **kwargs) -> httpx.Response:
    return httpx.request(method, base_url(cfg) + path, timeout=10.0, **kwargs)


def _healthy(cfg: dict) -> bool:
    try:
        r = httpx.get(base_url(cfg) + "/api/health", timeout=0.5)
        return r.status_code == 200 and r.json().get("service") == "orchterm"
    except Exception:
        return False


def ensure_daemon(cfg: dict) -> None:
    if _healthy(cfg):
        return
    home = home_dir()
    (home / "runtime").mkdir(parents=True, exist_ok=True)
    log = open(home / "runtime" / "daemon.log", "a")
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = (subprocess.CREATE_NEW_PROCESS_GROUP
                                   | getattr(subprocess, "DETACHED_PROCESS", 0)
                                   | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(
        [sys.executable, "-m", "orchterm", "serve", "--daemon"],
        stdin=subprocess.DEVNULL, stdout=log, stderr=log, **kwargs,
    )
    deadline = time.time() + 10
    while time.time() < deadline:
        if _healthy(cfg):
            return
        time.sleep(0.15)
    raise SystemExit("OrchTerm 守护进程启动失败，请查看 ~/.orchterm/runtime/daemon.log")


# ---------- serve ----------

def cmd_serve(args) -> int:
    ensure_config()
    cfg = load_config()
    host = args.host or cfg.get("host", "127.0.0.1")
    port = args.port or cfg.get("port", 8787)
    if _healthy(cfg) and not args.host and not args.port:
        url = base_url(cfg)
        print(f"OrchTerm 服务已在运行：{url}")
        if not args.daemon and not args.no_browser and os.environ.get("DISPLAY"):
            try:
                import webbrowser
                webbrowser.open(url)
            except Exception:
                pass
        return 0
    if args.daemon:
        os.environ.setdefault("ORCHTERM_DAEMON", "1")
        import uvicorn

        from .server import create_app

        uvicorn.run(create_app(), host=host, port=int(port), log_level="warning")
        return 0
    import uvicorn

    from .server import create_app

    url = f"http://{host}:{port}"
    print(f"OrchTerm 服务已启动：{url}")
    print("  浏览器打开上述地址即可使用；终端里可用 `orchterm new` / `orchterm attach <name>`。")
    if not args.no_browser and os.environ.get("DISPLAY"):
        def _open():
            time.sleep(1.0)
            try:
                import webbrowser
                webbrowser.open(url)
            except Exception:
                pass
        threading.Thread(target=_open, daemon=True).start()
    uvicorn.run(create_app(), host=host, port=int(port), log_level="warning")
    return 0


# ---------- attach ----------

def _readline(sock: socket.socket) -> bytes:
    buf = bytearray()
    while not buf.endswith(b"\n"):
        ch = sock.recv(1)
        if not ch:
            break
        buf.extend(ch)
    return bytes(buf)


def attach_terminal_windows(target: str, cfg: dict) -> int:
    """Windows 下通过 WebSocket 原始字节流附加终端。"""
    import msvcrt

    try:
        from websockets.sync.client import connect
    except ImportError:
        print("需要 websockets 库：pip install websockets", file=sys.stderr)
        return 1
    try:
        cols, rows = os.get_terminal_size().columns, os.get_terminal_size().lines
    except OSError:
        cols, rows = 120, 32
    ws_url = base_url(cfg).replace("http://", "ws://").replace("https://", "wss://")
    ws_url += f"/ws/raw/{target}"
    try:
        ws = connect(ws_url, max_size=None, open_timeout=5)
    except Exception as e:
        print(f"无法连接到 OrchTerm 服务: {e}", file=sys.stderr)
        return 1
    try:
        hello = json.loads(ws.recv(timeout=5))
    except Exception:
        ws.close()
        print("服务返回异常", file=sys.stderr)
        return 1
    if not hello.get("ok"):
        ws.close()
        print(hello.get("error") or "无法附加终端", file=sys.stderr)
        return 1
    ws.send(json.dumps({"op": "resize", "cols": cols, "rows": rows}))

    stop = threading.Event()

    def send_resize(*_):
        try:
            sz = os.get_terminal_size()
            ws.send(json.dumps({"op": "resize", "cols": sz.columns, "rows": sz.lines}))
        except Exception:
            pass

    def read_stdin():
        pending = False
        try:
            while not stop.is_set():
                if not msvcrt.kbhit():
                    time.sleep(0.01)
                    continue
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0"):
                    second = msvcrt.getwch()
                    seq = {"H": "A", "P": "B", "M": "C", "K": "D"}.get(second)
                    if seq:
                        ws.send(b"\x1b[" + seq.encode())
                    continue
                if pending:
                    pending = False
                    if ch == "d":
                        stop.set()
                        return
                    ws.send(b"\x02" + ch.encode())
                elif ch == "\x02":
                    pending = True
                else:
                    data = ch.encode("utf-8")
                    ws.send(data)
        except Exception:
            pass
        stop.set()

    threading.Thread(target=read_stdin, daemon=True).start()
    try:
        while not stop.is_set():
            try:
                data = ws.recv(timeout=0.5)
            except TimeoutError:
                continue
            except Exception:
                break
            out = data.encode("utf-8") if isinstance(data, str) else data
            try:
                os.write(sys.stdout.fileno(), out)
            except OSError:
                break
    finally:
        stop.set()
        try:
            ws.close()
        except Exception:
            pass
    print(f"\r\n[已分离自 {hello.get('name')}，会话仍在后台运行。重新进入：orchterm attach {hello.get('name')}]")
    return 0


def attach_terminal(target: str, cfg: dict) -> int:
    ensure_daemon(cfg)
    if os.name == "nt":
        return attach_terminal_windows(target, cfg)
    sock_path = home_dir() / "runtime" / "orchterm.sock"
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(str(sock_path))
    except OSError as e:
        print(f"无法连接到 OrchTerm 服务: {e}", file=sys.stderr)
        return 1
    try:
        cols, rows = os.get_terminal_size().columns, os.get_terminal_size().lines
    except OSError:
        cols, rows = 120, 32
    s.sendall(json.dumps({"op": "attach", "target": target, "cols": cols, "rows": rows}).encode() + b"\n")
    resp_line = _readline(s)
    try:
        resp = json.loads(resp_line.decode())
    except Exception:
        print("服务返回异常", file=sys.stderr)
        return 1
    if not resp.get("ok"):
        print(resp.get("error") or "无法附加终端", file=sys.stderr)
        return 1

    stdin_fd = sys.stdin.fileno()
    old_attrs = termios.tcgetattr(stdin_fd)
    tty.setraw(stdin_fd)
    stop = threading.Event()

    def send_resize(*_):
        try:
            sz = os.get_terminal_size()
            s.sendall(b"\x00ORCH:" + json.dumps({"op": "resize", "cols": sz.columns, "rows": sz.lines}).encode() + b"\n")
        except OSError:
            pass

    old_winch = signal.signal(signal.SIGWINCH, send_resize)

    def read_stdin():
        pending = False
        while not stop.is_set():
            try:
                data = os.read(stdin_fd, 4096)
            except OSError:
                break
            if not data:
                break
            out = bytearray()
            i = 0
            while i < len(data):
                b = data[i:i + 1]
                if pending:
                    pending = False
                    if b == b"d":
                        stop.set()
                        try:
                            s.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        return
                    out += b"\x02" + b
                elif b == b"\x02":
                    pending = True
                else:
                    out += b
                i += 1
            if out:
                try:
                    s.sendall(bytes(out))
                except OSError:
                    break
        stop.set()
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    threading.Thread(target=read_stdin, daemon=True).start()
    try:
        while not stop.is_set():
            try:
                data = s.recv(65536)
            except OSError:
                break
            if not data:
                break
            try:
                os.write(sys.stdout.fileno(), data)
            except OSError:
                break
    finally:
        stop.set()
        signal.signal(signal.SIGWINCH, old_winch)
        termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_attrs)
        try:
            s.close()
        except OSError:
            pass
    print(f"\r\n[已分离自 {resp.get('name')}，会话仍在后台运行。重新进入：orchterm attach {resp.get('name')}]")
    return 0


# ---------- terminal commands ----------

def cmd_new(args) -> int:
    cfg = load_config()
    ensure_daemon(cfg)
    command = " ".join(args.command) if args.command else None
    body = {"name": args.name, "cwd": args.cwd, "command": command}
    r = _api(cfg, "POST", "/api/terminals", json=body)
    data = r.json()
    if not data.get("ok"):
        print(data.get("message") or "创建失败", file=sys.stderr)
        return 1
    term = data["terminal"]
    if args.detach:
        print(f"{term['name']}\t{term['id']}\t{term['cwd']}")
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print(f"终端 {term['name']} 已在后台创建（当前不是交互式终端，未附加）。稍后可执行：orchterm attach {term['name']}")
        return 0
    return attach_terminal(term["name"], cfg)


def cmd_attach(args) -> int:
    cfg = load_config()
    target = args.target
    if not target:
        ensure_daemon(cfg)
        try:
            terms = _api(cfg, "GET", "/api/terminals").json()
        except Exception:
            terms = []
        alive = [t for t in terms if t["alive"]]
        if not alive:
            print("没有运行中的终端，先执行 orchterm new", file=sys.stderr)
            return 1
        target = alive[-1]["name"]
        print(f"附加到最近的终端：{target}")
    return attach_terminal(target, cfg)


def _resolve_terminal(cfg: dict, target: str) -> str | None:
    try:
        terms = _api(cfg, "GET", "/api/terminals").json()
    except Exception:
        return None
    for t in terms:
        if t["id"] == target or t["name"] == target:
            return t["id"]
    for t in terms:
        if t["name"].startswith(target) or t["id"].startswith(target):
            return t["id"]
    return None


def cmd_kill(args) -> int:
    cfg = load_config()
    ensure_daemon(cfg)
    tid = _resolve_terminal(cfg, args.target) or args.target
    r = _api(cfg, "DELETE", f"/api/terminals/{tid}")
    print(r.json().get("message"))
    return 0 if r.json().get("ok") else 1


def cmd_ls(args) -> int:
    cfg = load_config()
    if _healthy(cfg):
        state = _api(cfg, "GET", "/api/state").json()
    else:
        state = {"terminals": [], "sessions": []}
    if args.json:
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 0
    print("终端（OrchTerm 托管）")
    print(f"  {'名称':<14} {'状态':<6} {'PID':<8} {'目录'}")
    for t in state.get("terminals", []):
        print(f"  {t['name']:<14} {'运行中' if t['alive'] else '已结束':<6} {str(t['pid'] or '-'):<8} {t['cwd']}")
    if not state.get("terminals"):
        print("  （无）")
    print("Agent 会话")
    print(f"  {'状态':<8} {'类型':<20} {'位置':<20} {'来源':<4} 目录")
    for s in state.get("sessions", []):
        print(f"  {s['status_label']:<8} {s['agent_type']:<20} {s['location']:<20} {s['source_label']:<4} {s['cwd']}")
    if not state.get("sessions"):
        print("  （无）")
    return 0


def cmd_send(args) -> int:
    cfg = load_config()
    ensure_daemon(cfg)
    state = _api(cfg, "GET", "/api/state").json()
    target = next((s for s in state.get("sessions", []) if s["id"] == args.session or s["label"] == args.session), None)
    if not target:
        print("未找到会话", file=sys.stderr)
        return 1
    r = _api(cfg, "POST", f"/api/sessions/{target['id']}/send", json={"text": args.text})
    data = r.json()
    print(data.get("message"))
    return 0 if data.get("ok") else 1


# ---------- report / export / init ----------

def _detect_agent_pid(cfg: dict) -> int | None:
    matcher = AgentMatcher(cfg.get("agent_rules") or [])
    try:
        proc = psutil.Process(os.getpid())
    except psutil.NoSuchProcess:
        return None
    for parent in proc.parents():
        try:
            if matcher.match(parent.name(), parent.cmdline() or []):
                return parent.pid
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return None


def cmd_report(args) -> int:
    cfg = load_config()
    pid = args.pid
    if pid is None and not args.session and not args.tty:
        pid = _detect_agent_pid(cfg)
        if pid is None:
            pid = os.getppid()
    try:
        write_report(args.status, args.detail or "", session_id=args.session or "", pid=pid, tty=args.tty)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    return 0


def cmd_export(args) -> int:
    store = Store()
    out = Path(args.out) if args.out else (home_dir() / "exports" / time.strftime("orchterm-%Y%m%d-%H%M%S"))
    out.parent.mkdir(parents=True, exist_ok=True)
    sessions = store.export_sessions()
    history = store.export_history()
    commands = store.export_commands()
    if args.format in ("json", "both"):
        export_json(out.with_suffix(".json"), sessions, history, commands)
        print(out.with_suffix(".json"))
    if args.format in ("csv", "both"):
        export_csv(Path(str(out) + ".sessions.csv"), sessions)
        export_csv(Path(str(out) + ".history.csv"), history)
        print(str(out) + ".sessions.csv")
        print(str(out) + ".history.csv")
    return 0


def cmd_init(args) -> int:
    print(ensure_config())
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="orchterm", description="OrchTerm — 多 Agent 终端工作台")
    p.add_argument("--version", action="version", version=f"orchterm {__version__}")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("serve", help="启动 OrchTerm 服务（终端守护进程 + Web 工作台）")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--daemon", action="store_true", help="后台运行（内部使用）")
    s.add_argument("--no-browser", action="store_true")

    n = sub.add_parser("new", help="新建一个托管终端")
    n.add_argument("-d", "--detach", action="store_true", help="后台创建不附加")
    n.add_argument("-s", "--name", help="终端名称")
    n.add_argument("-c", "--cwd", help="工作目录")
    n.add_argument("command", nargs=argparse.REMAINDER, help="要运行的命令（默认交互式 shell）")

    a = sub.add_parser("attach", help="附加到托管终端（Ctrl-b d 分离）")
    a.add_argument("target", nargs="?")

    k = sub.add_parser("kill", help="终止托管终端")
    k.add_argument("target")

    l = sub.add_parser("ls", help="列出托管终端与 Agent 会话")
    l.add_argument("--json", action="store_true")

    sd = sub.add_parser("send", help="向 Agent 会话发送指令")
    sd.add_argument("session")
    sd.add_argument("text")

    r = sub.add_parser("report", help="主动上报 Agent 会话状态")
    r.add_argument("--status", required=True, choices=[st.value for st in Status])
    r.add_argument("--detail", default="")
    r.add_argument("--session", help="会话 id")
    r.add_argument("--pid", type=int, help="Agent 进程 pid（默认自动检测祖先进程）")
    r.add_argument("--tty", help="终端，如 pts/3")

    e = sub.add_parser("export", help="导出会话与状态历史")
    e.add_argument("--format", choices=["json", "csv", "both"], default="both")
    e.add_argument("--out", help="输出路径前缀")

    sub.add_parser("init", help="生成默认配置文件")

    args = p.parse_args(argv)
    if args.cmd == "serve":
        return cmd_serve(args)
    if args.cmd == "new":
        return cmd_new(args)
    if args.cmd == "attach":
        return cmd_attach(args)
    if args.cmd == "kill":
        return cmd_kill(args)
    if args.cmd == "ls":
        return cmd_ls(args)
    if args.cmd == "send":
        return cmd_send(args)
    if args.cmd == "report":
        return cmd_report(args)
    if args.cmd == "export":
        return cmd_export(args)
    if args.cmd == "init":
        return cmd_init(args)
    return cmd_serve(argparse.Namespace(host=None, port=None, daemon=False, no_browser=False))


if __name__ == "__main__":
    raise SystemExit(main())
