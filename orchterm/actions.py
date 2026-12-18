from __future__ import annotations

import os
import signal
import time

import psutil

from .models import Session


def _terminal_for(sess: Session, terminals):
    if not terminals or not sess.term_id:
        return None
    term = terminals.get(sess.term_id) if hasattr(terminals, "get") else None
    if term is not None and term.alive:
        return term
    return None


def _tty_inject(tty: str, text: str) -> tuple[bool, str]:
    """向外部终端注入输入（TIOCSTI，需要内核与权限允许）。"""
    if os.name == "nt":
        return False, "Windows 上无法向外部终端注入输入；可改用 OrchTerm 托管终端，或使用中断/终止"
    import fcntl
    import termios

    path = tty if tty.startswith("/") else f"/dev/{tty}"
    tiocsti = getattr(termios, "TIOCSTI", 0x5412)
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
    except OSError as e:
        return False, f"无法打开终端 {path}: {e}"
    try:
        data = text.replace("\n", "\r").encode()
        for ch in data:
            try:
                fcntl.ioctl(fd, tiocsti, bytes([ch]))
            except OSError as e:
                return False, f"当前系统不允许向外部终端注入输入（{e.strerror}）；可改用 OrchTerm 终端运行会话，或使用中断/终止"
        return True, "指令已发送"
    finally:
        os.close(fd)


def send_command(sess: Session, text: str, terminals=None) -> tuple[bool, str]:
    if not sess.alive:
        return False, "会话已结束"
    term = _terminal_for(sess, terminals)
    if term is not None:
        try:
            term.send_text(text)
            return True, "指令已发送"
        except Exception as e:
            return False, f"发送失败: {e}"
    if sess.tty:
        return _tty_inject(sess.tty, text)
    return False, "该会话没有可写入的终端，无法发送指令"


def interrupt(sess: Session, terminals=None) -> tuple[bool, str]:
    if not sess.alive:
        return False, "会话已结束"
    term = _terminal_for(sess, terminals)
    if term is not None:
        try:
            term.write(b"\x03")
            return True, "已发送中断信号"
        except Exception as e:
            return False, f"中断失败: {e}"
    if os.name == "nt":
        try:
            proc = psutil.Process(sess.pid)
            for p in [proc] + proc.children(recursive=True):
                p.terminate()
        except (psutil.Error, OSError) as e:
            return False, f"中断失败: {e}"
        return True, "已发送中断信号"
    try:
        if sess.pgid:
            os.killpg(sess.pgid, signal.SIGINT)
        elif sess.pid:
            os.kill(sess.pid, signal.SIGINT)
        else:
            return False, "找不到进程"
    except OSError as e:
        return False, f"中断失败: {e}"
    return True, "已发送中断信号"


def terminate(sess: Session) -> tuple[bool, str]:
    if not sess.alive or not sess.pid:
        return False, "会话已结束"
    try:
        proc = psutil.Process(sess.pid)
    except psutil.NoSuchProcess:
        return False, "进程已不存在"
    victims = [proc] + [p for p in proc.children(recursive=True)]
    for p in victims:
        try:
            p.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    deadline = time.time() + 1.5
    while time.time() < deadline:
        if not any(p.is_running() for p in victims):
            break
        time.sleep(0.05)
    for p in victims:
        try:
            if p.is_running():
                p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return True, "会话已终止"
