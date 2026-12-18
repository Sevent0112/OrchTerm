import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orchterm.server import create_app
from orchterm.service import Service


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    monkeypatch.setenv("ORCHTERM_HOME", str(h))
    h.mkdir(parents=True, exist_ok=True)
    (h / "config.json").write_text(
        '{"idle_threshold_seconds": 0.4, "poll_interval": 0.2, "notifications": {"desktop": false}}'
    )
    return h


def wait_until(predicate, timeout=5.0, interval=0.08):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return predicate()


def test_api_terminal_and_session_flow(home, tmp_path):
    svc = Service()
    app = create_app(svc)
    with TestClient(app) as client:
        assert client.get("/api/health").json()["ok"] is True
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200

        # 创建终端：直接运行一个交互脚本（像 shell 一样读一行、回显到文件）
        script = tmp_path / "claude"
        script.write_text('#!/bin/sh\nwhile read line; do echo "$line" >> "$(dirname "$0")/out.txt"; done\n')
        script.chmod(0o755)
        r = client.post("/api/terminals", json={"name": "work", "cwd": str(tmp_path), "command": str(script)})
        data = r.json()
        assert data["ok"], data
        tid = data["terminal"]["id"]

        st = wait_until(lambda: [x for x in client.get("/api/state").json()["sessions"] if x["term_id"] == tid])
        assert st, "agent session should appear"
        sid = st[0]["id"]
        assert st[0]["term_id"] == tid and st[0]["terminal_name"] == "work"
        assert st[0]["agent_type"] == "Claude Code"

        # 终端屏幕
        screen = client.get(f"/api/terminals/{tid}/screen").json()
        assert screen["alive"] is True and len(screen["lines"]) >= 5

        # 重命名 / 分组 / 忽略
        assert client.post(f"/api/sessions/{sid}/rename", json={"label": "builder"}).json()["ok"]
        assert client.post(f"/api/sessions/{sid}/group", json={"group": "g1"}).json()["ok"]
        assert client.post(f"/api/sessions/{sid}/ignore", json={"ignored": True}).json()["ok"]
        s = next(x for x in client.get("/api/state").json()["sessions"] if x["id"] == sid)
        assert s["label"] == "builder" and s["group"] == "g1" and s["ignored"] is True
        assert client.get("/api/state").json()["groups"] == ["g1"]

        # 发送指令
        r = client.post(f"/api/sessions/{sid}/send", json={"text": "hello-api"})
        assert r.json()["ok"], r.json()
        out = tmp_path / "out.txt"
        assert wait_until(lambda: out.exists() and "hello-api" in out.read_text())

        # 历史
        hist = client.get(f"/api/sessions/{sid}/history").json()
        assert any(h["status"] in ("running", "waiting") for h in hist)
        cmds = client.get(f"/api/sessions/{sid}/commands").json()
        assert cmds and cmds[0]["command"] == "hello-api" and cmds[0]["ok"] == 1

        # 上报
        assert client.post("/api/report", json={"status": "waiting", "pid": s["pid"], "detail": "api"}).json()["ok"]
        assert wait_until(lambda: next((x for x in client.get("/api/state").json()["sessions"] if x["id"] == sid and x["reported"]), None))

        # 导出
        r = client.get("/api/export?format=json")
        assert r.status_code == 200 and "builder" in r.text
        r = client.get("/api/export?format=csv&kind=history")
        assert r.status_code == 200 and "status" in r.text

        # 编排面板数据
        assert client.post("/api/orchestrations/reload").json()["ok"]

        # 终止会话
        r = client.post(f"/api/sessions/{sid}/terminate")
        assert r.json()["ok"], r.json()
        assert wait_until(lambda: next((x for x in client.get("/api/state").json()["sessions"] if x["id"] == sid and not x["alive"]), None))

        # 终端（直接运行 agent，终止 agent 后终端也随之结束）
        assert wait_until(lambda: not any(t["id"] == tid for t in client.get("/api/terminals").json()))


def test_api_terminal_input_and_validation(home, tmp_path):
    svc = Service()
    app = create_app(svc)
    with TestClient(app) as client:
        r = client.post("/api/terminals", json={"cwd": str(tmp_path),
                                                "command": 'bash -c "read x; echo got:$x > out.txt; sleep 20"'})
        tid = r.json()["terminal"]["id"]
        assert client.post(f"/api/terminals/{tid}/input", json={"data": "abc\r"}).json()["ok"]
        out = tmp_path / "out.txt"
        assert wait_until(lambda: out.exists() and "got:abc" in out.read_text())
        # 空指令 / 未知会话
        assert client.post("/api/sessions/nope/send", json={"text": "x"}).status_code == 400
        assert client.post("/api/sessions/nope/terminate").status_code == 400
        assert client.post("/api/terminals", json={"cwd": "/definitely/not/here"}).status_code == 400
        assert client.get("/api/terminals/nope/screen").status_code == 404
        r = client.post("/api/terminals", json={"cwd": str(tmp_path), "command": "no-such-cmd-xyz"})
        assert r.status_code == 400 and "找不到命令" in r.json()["message"]
        # 粘贴与回看历史参数
        r = client.post("/api/terminals", json={"cwd": str(tmp_path),
                                                "command": 'bash -c "for i in $(seq 1 40); do echo h-$i; done; read x; echo got:$x > out2.txt; sleep 20"'})
        tid2 = r.json()["terminal"]["id"]
        assert wait_until(lambda: any("h-40" in l for l in client.get(f"/api/terminals/{tid2}/screen").json()["lines"]))
        snap = client.get(f"/api/terminals/{tid2}/screen?scroll=999").json()
        assert snap["scroll"] == snap["max_scroll"] and snap["max_scroll"] >= 8 and snap["cursor"] == [-1, -1]
        assert "rich" in snap
        assert client.post(f"/api/terminals/{tid2}/input", json={"paste": "pv"}).json()["ok"]
        assert client.post(f"/api/terminals/{tid2}/input", json={"key": "enter"}).json()["ok"]
        out2 = tmp_path / "out2.txt"
        assert wait_until(lambda: out2.exists() and "got:pv" in out2.read_text())
        assert client.delete(f"/api/terminals/{tid2}").json()["ok"]
        assert client.delete(f"/api/terminals/{tid}").json()["ok"]


def test_websocket_terminal_stream_and_input(home, tmp_path):
    svc = Service()
    app = create_app(svc)
    with TestClient(app) as client:
        r = client.post("/api/terminals", json={"cwd": str(tmp_path),
                                                "command": 'bash -c "echo hello-ws; read x; echo got:$x > out.txt; sleep 20"'})
        tid = r.json()["terminal"]["id"]
        with client.websocket_connect(f"/ws/terminals/{tid}") as ws:
            first = ws.receive_json()
            assert first["t"] == "snap" and first["alive"] is True
            # 等待输出出现在 diff 或 snap 中
            seen = any("hello-ws" in line for line in first["lines"])
            deadline = time.time() + 4
            while not seen and time.time() < deadline:
                msg = ws.receive_json()
                if msg["t"] == "snap":
                    seen = any("hello-ws" in line for line in msg["lines"])
                elif msg["t"] == "diff":
                    seen = any(any("hello-ws" in seg[0] for seg in row) for _, row in msg["rows"])
            assert seen, "output should stream over websocket"
            ws.send_json({"op": "input", "data": "ws-in\r"})
            out = tmp_path / "out.txt"
            assert wait_until(lambda: out.exists() and "got:ws-in" in out.read_text())
        # 原始字节流（CLI attach 用）
        with client.websocket_connect(f"/ws/raw/{tid}") as ws:
            hello = ws.receive_json()
            assert hello["ok"] is True
            ws.send_bytes(b"raw-in\r")
            out2 = tmp_path / "out2.txt"
            assert wait_until(lambda: True)
            got = False
            deadline = time.time() + 4
            while time.time() < deadline and not got:
                data = ws.receive()
                got = bool(data.get("bytes") and b"raw-in" in data["bytes"])
            assert got
        client.delete(f"/api/terminals/{tid}")
