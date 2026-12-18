from __future__ import annotations

import os
import shutil
import subprocess
import threading
from datetime import datetime

from .models import Session


def in_quiet_hours(cfg: dict, now: datetime | None = None) -> bool:
    qh = cfg.get("quiet_hours")
    if not qh:
        return False
    now = now or datetime.now()
    try:
        sh, sm = map(int, qh["start"].split(":"))
        eh, em = map(int, qh["end"].split(":"))
    except (KeyError, ValueError, AttributeError):
        return False
    cur = now.hour * 60 + now.minute
    start, end = sh * 60 + sm, eh * 60 + em
    if start == end:
        return False
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end


def _post_json(url: str, payload: dict) -> None:
    try:
        import httpx

        httpx.post(url, json=payload, timeout=5.0)
    except Exception:
        pass


def desktop_notify(title: str, body: str) -> None:
    if shutil.which("notify-send"):
        try:
            subprocess.Popen(["notify-send", title, body], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    # 终端 OSC 9 通知作为兜底
    if os.name != "nt":
        try:
            with open("/dev/tty", "w") as tty:
                tty.write(f"\x1b]9;{title}: {body}\x07")
                tty.flush()
        except OSError:
            pass


def notify_waiting(cfg: dict, sess: Session, now: datetime | None = None) -> None:
    if sess.ignored or in_quiet_hours(cfg, now):
        return
    ncfg = cfg.get("notifications") or {}
    title = "OrchTerm：会话等待输入"
    body = f"{sess.display_name}（{sess.agent_type}）{sess.location} 正在等待输入"
    if ncfg.get("desktop", True):
        desktop_notify(title, body)
    if ncfg.get("webhook_url"):
        threading.Thread(
            target=_post_json,
            args=(ncfg["webhook_url"], {"event": "waiting_input", "session": sess.to_dict(), "message": body}),
            daemon=True,
        ).start()
    if ncfg.get("slack_webhook_url"):
        threading.Thread(
            target=_post_json,
            args=(ncfg["slack_webhook_url"], {"text": f"*{title}*\n{body}"}),
            daemon=True,
        ).start()
