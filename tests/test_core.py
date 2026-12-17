import os
import pty
import stat
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orchterm import actions
from orchterm.config import DEFAULT_CONFIG, load_config
from orchterm.discovery import Tracker, write_report
from orchterm.models import Session, Status
from orchterm.orchestrator import Orchestrator, selector_matches
from orchterm.service import Service
from orchterm.store import Store, export_csv, export_json
from orchterm.terminal import TerminalManager


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    monkeypatch.setenv("ORCHTERM_HOME", str(h))
    h.mkdir(parents=True, exist_ok=True)
    (h / "config.json").write_text(
        '{"idle_threshold_seconds": 0.4, "poll_interval": 0.2, "notifications": {"desktop": false}}'
    )
    return h


def make_agent(directory: Path, name: str = "claude") -> Path:
    script = directory / name
    script.write_text("#!/bin/sh\nwhile read line; do echo \"$line\" >> \"$(dirname \"$0\")/out.txt\"; done\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def wait_tick(svc, predicate, timeout=6.0, interval=0.08):
    def check():
        svc.tick()
        return predicate()
    return wait_until(check, timeout=timeout, interval=interval)


def wait_until(predicate, timeout=6.0, interval=0.08):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return predicate()


def test_terminal_session_output_and_input(home, tmp_path):
    mgr = TerminalManager()
    t = mgr.create(name="work", cwd=str(tmp_path), command=["bash", "-c", 'echo hello-orchterm; read line; echo "got:$line" > out.txt; sleep 30'])
    assert wait_until(lambda: any("hello-orchterm" in line for line in t.snapshot()["lines"]))
    t.send_text("ping\n")
    assert wait_until(lambda: (tmp_path / "out.txt").exists() and "got:ping" in (tmp_path / "out.txt").read_text())
    ok, msg = mgr.kill("work")
    assert ok
    assert wait_until(lambda: not t.alive)


def test_agent_discovery_inside_terminal_and_actions(home, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    script = make_agent(proj, "claude")
    svc = Service()
    term = svc.create_terminal(name="work", cwd=str(proj), command=[str(script)])

    found = wait_tick(svc, lambda: [s for s in svc.state()["sessions"]
                                    if s["agent_type"] == "Claude Code" and s["term_id"] == term["id"]])
    assert found, "agent in managed terminal should be discovered"
    s = found[0]
    assert s["term_id"] == term["id"]
    assert s["terminal_name"] == "work"
    assert s["backend"] == "term"
    assert s["cwd"] == str(proj)
    assert s["location"] == "终端 work"
    assert s["status"] in ("running", "waiting")
    assert s["source_label"] == "推断"

    # 空闲 -> 等待输入
    assert wait_tick(svc, lambda: next((x for x in svc.state()["sessions"] if x["id"] == s["id"] and x["status"] == "waiting"), None))

    # 发送指令（直接写入托管终端的 pty）
    ok, msg = svc.send(s["id"], "hello-orchterm")
    assert ok, msg
    assert wait_until(lambda: (proj / "out.txt").exists() and "hello-orchterm" in (proj / "out.txt").read_text())
    assert svc.store.command_history()[0]["command"] == "hello-orchterm"

    # 主动上报优先
    svc.report("error", "manual", pid=s["pid"])
    svc.tick()
    s2 = next(x for x in svc.state()["sessions"] if x["id"] == s["id"])
    assert s2["status"] == "error" and s2["reported"] is True and s2["source_label"] == "上报"

    # 重命名 / 任务组 / 忽略
    svc.rename(s["id"], "builder")
    svc.set_group(s["id"], "g1")
    svc.set_ignored(s["id"], True)
    s3 = next(x for x in svc.state()["sessions"] if x["id"] == s["id"])
    assert s3["label"] == "builder" and s3["group"] == "g1" and s3["ignored"] is True

    # 终止 Agent 进程 -> 已完成（终端本身仍在）
    ok, msg = svc.terminate(s["id"])
    assert ok, msg
    assert wait_tick(svc, lambda: next((x for x in svc.state()["sessions"] if x["id"] == s["id"] and not x["alive"]), None))
    s4 = next(x for x in svc.state()["sessions"] if x["id"] == s["id"])
    assert s4["status"] == "completed"
    svc.terminals.kill(term["id"])


def test_interrupt_agent_in_terminal(home, tmp_path):
    proj = tmp_path / "proj2"
    proj.mkdir()
    script = make_agent(proj, "claude")
    svc = Service()
    term = svc.create_terminal(cwd=str(proj), command=[str(script)])
    s = wait_tick(svc, lambda: next((x for x in svc.state()["sessions"] if x["term_id"] == term["id"]), None))
    assert s
    ok, msg = svc.interrupt(s["id"])
    assert ok, msg
    assert wait_tick(svc, lambda: next((x for x in svc.state()["sessions"] if x["id"] == s["id"] and not x["alive"]), None))
    svc.terminals.kill(term["id"])


def test_external_agent_process_discovered(home, tmp_path):
    import subprocess

    proj = tmp_path / "ext"
    proj.mkdir()
    script = make_agent(proj, "codex")
    pidfile = tmp_path / "agent.pid"
    code = (
        "import os, pty, sys, time\n"
        "if os.fork() > 0: os._exit(0)\n"
        "pid, fd = pty.fork()\n"
        "if pid == 0:\n"
        "    os.chdir(%r); os.execv(%r, [%r])\n"
        "open(%r, 'w').write(str(pid))\n"
        "time.sleep(60)\n" % (str(proj), str(script), str(script), str(pidfile))
    )
    helper = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
    helper.wait()
    try:
        pid = int(wait_until(lambda: pidfile.exists() and pidfile.read_text().strip() or 0, timeout=5))
        tracker = Tracker(load_config())
        found = wait_until(lambda: [s for s in tracker.poll() if s.agent_type == "OpenAI Codex" and s.backend == "tty"])
        assert found, "external tty agent should be discovered"
        s = found[0]
        assert s.tty and s.pid == pid
        assert s.location.startswith("/dev/pts/")
        assert s.term_id == ""
    finally:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def test_orchestration_end_to_end(home, tmp_path):
    proj_a = tmp_path / "a"; proj_a.mkdir()
    proj_b = tmp_path / "b"; proj_b.mkdir()
    make_agent(proj_a, "claude")
    make_agent(proj_b, "codex")
    svc = Service()
    ta = svc.create_terminal(name="A", cwd=str(proj_a), command=[str(proj_a / "claude")])
    tb = svc.create_terminal(name="B", cwd=str(proj_b), command=[str(proj_b / "codex")])
    sa = wait_tick(svc, lambda: next((s for s in svc.state()["sessions"] if s["term_id"] == ta["id"]), None))
    sb = wait_tick(svc, lambda: next((s for s in svc.state()["sessions"] if s["term_id"] == tb["id"]), None))
    assert sa and sb
    svc.rename(sa["id"], "builder")
    svc.rename(sb["id"], "tester")
    svc.cfg["orchestrations"] = [{"name": "build→test", "from": "builder", "to": "tester", "send": "run-tests"}]
    svc.tick()
    assert svc.state()["runs"] == []
    svc.terminate(sa["id"])
    assert wait_tick(svc, lambda: svc.state()["runs"] and svc.state()["runs"][0]["status"] == "sent")
    assert wait_until(lambda: (proj_b / "out.txt").exists() and "run-tests" in (proj_b / "out.txt").read_text())
    svc.terminals.kill(ta["id"]); svc.terminals.kill(tb["id"])


def test_orchestrator_wait_for_and_retry(home):
    store = Store()
    a = Session(id="a", agent_type="Claude Code", cwd="/x", location="终端 A", pid=1, pgid=1, tty=None,
                started_at=1, last_activity=1, status=Status.RUNNING, label="builder")
    b = Session(id="b", agent_type="Codex", cwd="/y", location="终端 B", pid=2, pgid=2, tty=None,
                started_at=1, last_activity=1, status=Status.RUNNING, label="tester")
    c = Session(id="c", agent_type="Codex", cwd="/z", location="终端 C", pid=3, pgid=3, tty=None,
                started_at=1, last_activity=1, status=Status.RUNNING, label="deployer")
    assert selector_matches("builder", a) and selector_matches("Codex", b) and selector_matches("y", b)

    sent = []
    orch = Orchestrator({"orchestrations": [{"name": "deploy", "from": "builder", "to": "deployer",
                                             "send": "ship", "wait_for": ["tester"]}]},
                        store, lambda s, t: (sent.append((s.id, t)) or (True, "sent")))
    assert orch.observe([a, b, c]) == []
    a.status = Status.COMPLETED
    assert orch.observe([a, b, c]) == [] and sent == []  # 依赖未完成
    b.status = Status.COMPLETED
    msgs = orch.observe([a, b, c])
    assert sent == [("c", "ship")], msgs
    assert orch.observe([a, b, c]) == [] and len(sent) == 1

    # 目标缺失 -> 失败记录 -> 补上目标后可重试
    store2 = Store(home / "other.db")
    a2 = Session(**{**a.__dict__, "status": Status.RUNNING})
    orch2 = Orchestrator({"orchestrations": [{"name": "r", "from": "builder", "to": "tester", "send": "go"}]},
                         store2, lambda s, t: (True, "sent"))
    orch2.observe([a2])
    a2.status = Status.COMPLETED
    msgs = orch2.observe([a2])
    assert any("失败" in m for m in msgs)
    run = store2.list_runs()[0]
    assert run.status == "failed"
    ok, _ = orch2.retry(run.id, [a2, b])
    assert ok and store2.list_runs()[0].status == "sent"


def test_store_persistence_and_meta(home, tmp_path):
    store = Store()
    s = Session(
        id="term:t1:100:1", agent_type="Claude Code", cwd="/tmp/a", location="终端 work",
        pid=100, pgid=100, tty=None, started_at=100.0, last_activity=200.0,
        status=Status.WAITING, term_id="t1", terminal_name="work",
    )
    store.save_sessions([s], now=200.0)
    store.set_label(s.id, "builder")
    store.set_group(s.id, "g1")
    store.set_ignored(s.id, True)
    store.add_status_history(s.id, Status.RUNNING, "inferred", 100.0)
    store.add_status_history(s.id, Status.WAITING, "reported", 200.0)
    store.add_command_history(s.id, "run tests", "user", True, 201.0)

    store2 = Store()
    loaded = store2.get_session(s.id)
    assert loaded.label == "builder" and loaded.group == "g1" and loaded.ignored is True
    assert loaded.term_id == "t1" and loaded.terminal_name == "work"
    loaded.label, loaded.group, loaded.ignored = "", "", False
    store2.save_sessions([loaded], now=210.0)
    again = Store().get_session(s.id)
    assert again.label == "" and again.group == "" and again.ignored is False

    store2.create_group("g1")
    assert store2.list_groups() == ["g1"]
    store2.delete_group("g1")
    assert Store().get_session(s.id).group == ""
    assert [h["status"] for h in store2.status_history(s.id)] == ["waiting", "running"]
    assert store2.command_history()[0]["command"] == "run tests"

    out = tmp_path / "export"
    export_json(out.with_suffix(".json"), store2.export_sessions(), store2.export_history(), store2.export_commands())
    export_csv(out.with_suffix(".csv"), store2.export_sessions())
    assert '"agent_type": "Claude Code"' in out.with_suffix(".json").read_text()
    assert "agent_type" in out.with_suffix(".csv").read_text()


def test_report_file_and_quiet_hours(home):
    from datetime import datetime
    from orchterm.discovery import read_reports
    from orchterm.notifier import in_quiet_hours

    write_report("waiting", "need input", pid=4321, now=1000.0)
    reps = read_reports(ttl=10, now=1005.0)
    assert len(reps) == 1 and reps[0]["pid"] == 4321 and reps[0]["status"] == "waiting"
    assert read_reports(ttl=10, now=1020.0) == []

    cfg = {"quiet_hours": {"start": "23:00", "end": "08:00"}}
    assert in_quiet_hours(cfg, datetime(2026, 1, 1, 23, 30))
    assert in_quiet_hours(cfg, datetime(2026, 1, 1, 3, 0))
    assert not in_quiet_hours(cfg, datetime(2026, 1, 1, 12, 0))
    assert not in_quiet_hours({"quiet_hours": None}, datetime(2026, 1, 1, 12, 0))


def test_config_defaults_and_override(home):
    (home / "config.json").write_text('{"idle_threshold_seconds": 7, "notifications": {"desktop": false}}')
    cfg = load_config()
    assert cfg["idle_threshold_seconds"] == 7
    assert cfg["notifications"]["desktop"] is False
    assert cfg["notifications"]["webhook_url"] is None
    assert len(cfg["agent_rules"]) == 4


def test_terminal_colors_scrollback_and_paste(home, tmp_path):
    mgr = TerminalManager()
    t = mgr.create(name="color", cwd=str(tmp_path), command=[
        "bash", "-c",
        r'printf "\033[31mRED\033[0m \033[1;44mBLUE\033[0m\r\n"; for i in $(seq 1 40); do echo "hist-$i"; done; read x; echo "got:$x" > out.txt; sleep 20',
    ])
    assert wait_until(lambda: any("hist-40" in line for line in t.snapshot()["lines"]))

    snap = t.snapshot()
    all_snaps = [snap, t.snapshot(scroll=snap["max_scroll"])]
    flat = [(seg[0], seg[1], seg[2], seg[3]) for sn in all_snaps for row in sn["rich"] for seg in row]
    assert any("RED" in txt and fg == "red" for txt, fg, bg, fl in flat), flat[:10]
    assert any("BLUE" in txt and bg == "blue" and (fl & 1) for txt, fg, bg, fl in flat), flat[:10]

    # 回看历史
    assert snap["max_scroll"] >= 8
    back = t.snapshot(scroll=5)
    assert back["scroll"] == 5
    assert back["cursor"] == [-1, -1]
    assert back["lines"] != snap["lines"]
    assert any("hist-" in line for line in back["lines"])
    # 回看超过上限时被钳制
    assert t.snapshot(scroll=99999)["scroll"] == snap["max_scroll"]

    # 粘贴 + 回车
    t.paste_text("pasted-text")
    t.send_keys("enter")
    assert wait_until(lambda: (tmp_path / "out.txt").exists() and "got:pasted-text" in (tmp_path / "out.txt").read_text())

    # 动态 ctrl 键
    t.send_keys("ctrl-c")
    mgr.kill("color")


def test_create_terminal_rejects_unknown_command(home, tmp_path):
    svc = Service()
    with pytest.raises(ValueError):
        svc.create_terminal(cwd=str(tmp_path), command=["definitely-not-a-real-binary-xyz"])
    with pytest.raises(ValueError):
        svc.create_terminal(cwd="/definitely/not/here")
