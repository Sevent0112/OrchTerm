from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import home_dir
from .service import Service
from .store import export_csv, export_json

STATIC_DIR = Path(__file__).parent / "static"


def attach_socket_path() -> Path:
    return home_dir() / "runtime" / "orchterm.sock"


class Hub:
    def __init__(self):
        self.queues: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.queues.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.queues.discard(q)

    def publish(self, message: dict) -> None:
        for q in list(self.queues):
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:
                pass


def create_app(service: Service | None = None) -> FastAPI:
    hub = Hub()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        svc = service or Service()
        app.state.service = svc
        app.state.hub = hub
        stop = asyncio.Event()

        async def poll_loop():
            interval = max(0.15, float(svc.cfg.get("poll_interval", 0.5)))
            last = -1
            while not stop.is_set():
                try:
                    await asyncio.to_thread(svc.tick)
                    if svc.version != last:
                        last = svc.version
                        hub.publish({"version": svc.version})
                except Exception:
                    pass
                await asyncio.to_thread(svc.refresh_event.wait, interval)
                svc.refresh_event.clear()

        poll_task = asyncio.create_task(poll_loop())

        sock_path = attach_socket_path()
        unix_server = None
        if not getattr(asyncio, "WindowsProactorEventLoopPolicy", None) or os.name != "nt":
            try:
                sock_path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    sock_path.unlink()
                except OSError:
                    pass
                unix_server = await asyncio.start_unix_server(
                    lambda r, w: handle_attach(svc, r, w), path=str(sock_path)
                )
            except (OSError, NotImplementedError):
                unix_server = None
        try:
            yield
        finally:
            stop.set()
            poll_task.cancel()
            if unix_server is not None:
                unix_server.close()
                try:
                    await unix_server.wait_closed()
                except Exception:
                    pass
                try:
                    sock_path.unlink()
                except OSError:
                    pass
            svc.store.close()

    app = FastAPI(title="OrchTerm", version="0.5.0", lifespan=lifespan)
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    def svc() -> Service:
        return app.state.service

    @app.get("/")
    async def index():
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/api/health")
    async def health():
        return {"ok": True, "service": "orchterm"}

    @app.get("/api/state")
    async def state():
        return await asyncio.to_thread(svc().state)

    @app.get("/api/events")
    async def events(request: Request):
        q = hub.subscribe()

        async def gen():
            try:
                yield f"data: {json.dumps({'version': svc().version})}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=15)
                        yield f"data: {json.dumps(msg)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            finally:
                hub.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/refresh")
    async def refresh():
        await asyncio.to_thread(svc().tick)
        return {"ok": True, "message": "已刷新"}

    # ---- session actions ----

    def _result(ok: bool, msg: str) -> JSONResponse:
        return JSONResponse({"ok": ok, "message": msg}, status_code=200 if ok else 400)

    @app.post("/api/sessions/{sid:path}/send")
    async def session_send(sid: str, request: Request):
        body = await request.json()
        text = (body.get("text") or "").strip()
        if not text:
            return _result(False, "指令不能为空")
        ok, msg = await asyncio.to_thread(svc().send, sid, text)
        return _result(ok, msg)

    @app.post("/api/sessions/{sid:path}/interrupt")
    async def session_interrupt(sid: str):
        ok, msg = await asyncio.to_thread(svc().interrupt, sid)
        return _result(ok, msg)

    @app.post("/api/sessions/{sid:path}/terminate")
    async def session_terminate(sid: str):
        ok, msg = await asyncio.to_thread(svc().terminate, sid)
        return _result(ok, msg)

    @app.post("/api/sessions/{sid:path}/rename")
    async def session_rename(sid: str, request: Request):
        body = await request.json()
        ok, msg = await asyncio.to_thread(svc().rename, sid, body.get("label") or "")
        return _result(ok, msg)

    @app.post("/api/sessions/{sid:path}/ignore")
    async def session_ignore(sid: str, request: Request):
        body = await request.json()
        ok, msg = await asyncio.to_thread(svc().set_ignored, sid, bool(body.get("ignored")))
        return _result(ok, msg)

    @app.post("/api/sessions/{sid:path}/group")
    async def session_group(sid: str, request: Request):
        body = await request.json()
        ok, msg = await asyncio.to_thread(svc().set_group, sid, body.get("group") or "")
        return _result(ok, msg)

    @app.get("/api/sessions/{sid:path}/history")
    async def session_history(sid: str):
        return await asyncio.to_thread(svc().session_history, sid, 30)

    @app.get("/api/sessions/{sid:path}/commands")
    async def session_commands(sid: str):
        return await asyncio.to_thread(svc().session_commands, sid, 20)

    @app.post("/api/groups")
    async def group_create(request: Request):
        body = await request.json()
        ok, msg = await asyncio.to_thread(svc().create_group, body.get("name") or "")
        return _result(ok, msg)

    @app.delete("/api/groups/{name:path}")
    async def group_delete(name: str):
        ok, msg = await asyncio.to_thread(svc().delete_group, name)
        return _result(ok, msg)

    @app.post("/api/orchestrations/reload")
    async def orch_reload():
        ok, msg = await asyncio.to_thread(svc().reload_config)
        return _result(ok, msg)

    @app.post("/api/orchestrations/retry/{run_id}")
    async def orch_retry(run_id: int):
        ok, msg = await asyncio.to_thread(svc().retry_run, run_id)
        return _result(ok, msg)

    @app.post("/api/report")
    async def report(request: Request):
        body = await request.json()
        ok, msg = await asyncio.to_thread(
            svc().report, body.get("status", ""), body.get("detail") or "",
            body.get("session_id") or "", body.get("pid"), body.get("tty"),
        )
        return _result(ok, msg)

    # ---- terminals ----

    @app.get("/api/terminals")
    async def terminals_list():
        return await asyncio.to_thread(svc().terminal_list)

    @app.post("/api/terminals")
    async def terminal_create(request: Request):
        body = await request.json()
        try:
            t = await asyncio.to_thread(
                svc().create_terminal, body.get("name") or None, body.get("cwd") or None,
                body.get("command") or None, int(body.get("cols") or 120), int(body.get("rows") or 32),
            )
        except ValueError as e:
            return _result(False, str(e))
        return JSONResponse({"ok": True, "terminal": t})

    @app.delete("/api/terminals/{target:path}")
    async def terminal_kill(target: str):
        ok, msg = await asyncio.to_thread(svc().kill_terminal, target)
        return _result(ok, msg)

    @app.post("/api/terminals/{target:path}/input")
    async def terminal_input(target: str, request: Request):
        body = await request.json()
        ok, msg = await asyncio.to_thread(
            svc().terminal_input, target, body.get("data"), body.get("key"), body.get("paste")
        )
        return _result(ok, msg)

    @app.post("/api/terminals/{target:path}/resize")
    async def terminal_resize(target: str, request: Request):
        body = await request.json()
        ok = await asyncio.to_thread(svc().terminal_resize, target, int(body.get("cols") or 120), int(body.get("rows") or 32))
        return _result(ok, "ok" if ok else "终端不存在")

    @app.websocket("/ws/terminals/{target:path}")
    async def terminal_ws(websocket: WebSocket, target: str):
        await websocket.accept()
        term = svc().terminal(target)
        if term is None or not term.alive:
            await websocket.send_json({"t": "closed", "message": "终端不存在或已结束"})
            await websocket.close()
            return

        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        send_lock = asyncio.Lock()

        def on_output(data: bytes) -> None:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

        term.subscribe(on_output)
        state = {
            "scroll": 0, "rich": None, "cols": 0, "rows": 0,
            "cursor": None, "title": None, "alive": None,
        }

        async def send(message: dict) -> None:
            async with send_lock:
                await websocket.send_json(message)

        async def send_full(scroll: int) -> None:
            snap = term.snapshot(scroll=scroll)
            state.update(scroll=snap["scroll"], rich=snap["rich"], cols=snap["cols"],
                         rows=snap["rows"], cursor=snap["cursor"], title=snap["title"],
                         alive=snap["alive"])
            await send({"t": "snap", **snap})

        async def push() -> None:
            if state["scroll"] != 0:
                return
            snap = term.snapshot(0)
            size_changed = (state["rich"] is None or snap["cols"] != state["cols"]
                            or snap["rows"] != state["rows"])
            if size_changed:
                await send_full(0)
                return
            diffs = [[i, row] for i, row in enumerate(snap["rich"]) if row != state["rich"][i]]
            meta_changed = (snap["cursor"] != state["cursor"] or snap["title"] != state["title"]
                            or snap["alive"] != state["alive"])
            if not diffs and not meta_changed:
                return
            state.update(rich=snap["rich"], cursor=snap["cursor"], title=snap["title"], alive=snap["alive"])
            await send({"t": "diff", "rows": diffs, "cursor": snap["cursor"],
                        "title": snap["title"], "alive": snap["alive"], "max_scroll": snap["max_scroll"]})

        async def sender() -> None:
            await send_full(0)
            while True:
                await event.wait()
                event.clear()
                await asyncio.sleep(0.012)
                event.clear()
                await push()

        async def receiver() -> None:
            while True:
                msg = await websocket.receive_json()
                op = msg.get("op")
                if op == "input":
                    data = msg.get("data") or ""
                    if data:
                        if state["scroll"]:
                            await send_full(0)
                        term.write(data.encode())
                elif op == "key":
                    if state["scroll"]:
                        await send_full(0)
                    try:
                        term.send_keys(msg.get("key") or "")
                    except (ValueError, RuntimeError, OSError):
                        pass
                elif op == "paste":
                    if state["scroll"]:
                        await send_full(0)
                    try:
                        term.paste_text(msg.get("text") or "")
                    except (RuntimeError, OSError):
                        pass
                elif op == "resize":
                    term.resize(int(msg.get("cols") or 120), int(msg.get("rows") or 32))
                elif op == "scroll":
                    await send_full(int(msg.get("scroll") or 0))
                elif op == "refresh":
                    await send_full(state["scroll"])

        tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                if not t.cancelled():
                    t.exception()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            term.unsubscribe(on_output)
            for t in tasks:
                t.cancel()

    @app.websocket("/ws/raw/{target}")
    async def terminal_ws_raw(websocket: WebSocket, target: str):
        """CLI 附加用的原始字节流（Windows 上替代 Unix socket）。"""
        await websocket.accept()
        term = svc().terminal(target)
        if term is None or not term.alive:
            await websocket.send_json({"ok": False, "error": "终端不存在或已结束"})
            await websocket.close()
            return
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=500)

        def on_output(data: bytes) -> None:
            try:
                loop.call_soon_threadsafe(q.put_nowait, data)
            except (RuntimeError, asyncio.QueueFull):
                pass

        term.subscribe(on_output)
        await websocket.send_json({"ok": True, "id": term.id, "name": term.name,
                                   "cols": term.cols, "rows": term.rows})
        buf = term.replay()
        if buf:
            await websocket.send_bytes(buf)

        async def pump_out() -> None:
            while True:
                data = await q.get()
                if not data:
                    await websocket.close()
                    return
                await websocket.send_bytes(data)

        async def pump_in() -> None:
            while True:
                msg = await websocket.receive()
                if msg.get("type") == "websocket.disconnect":
                    return
                if msg.get("text") is not None:
                    try:
                        ctl = json.loads(msg["text"])
                    except Exception:
                        continue
                    if ctl.get("op") == "resize":
                        term.resize(int(ctl.get("cols") or 120), int(ctl.get("rows") or 32))
                elif msg.get("bytes"):
                    try:
                        term.write(msg["bytes"])
                    except (RuntimeError, OSError):
                        return

        tasks = [asyncio.create_task(pump_out()), asyncio.create_task(pump_in())]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                if not t.cancelled():
                    t.exception()
        finally:
            term.unsubscribe(on_output)
            for t in tasks:
                t.cancel()

    @app.get("/api/terminals/{target:path}/screen")
    async def terminal_screen(target: str, scroll: int = Query(0)):
        snap = await asyncio.to_thread(svc().terminal_screen, target, scroll)
        if snap is None:
            raise HTTPException(status_code=404, detail="终端不存在")
        return snap

    # ---- export ----

    @app.get("/api/export")
    async def export(format: str = Query("json"), kind: str = Query("sessions")):
        sessions, history, commands = await asyncio.to_thread(svc().export_data)
        stamp = __import__("time").strftime("%Y%m%d-%H%M%S")
        if format == "json":
            content = json.dumps({"sessions": sessions, "status_history": history, "commands": commands},
                                 ensure_ascii=False, indent=2)
            return Response(content, media_type="application/json",
                            headers={"Content-Disposition": f'attachment; filename="orchterm-{stamp}.json"'})
        rows = {"sessions": sessions, "history": history, "commands": commands}.get(kind, sessions)
        import csv
        import io

        buf = io.StringIO()
        if rows:
            w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="orchterm-{stamp}-{kind}.csv"'})

    return app


async def handle_attach(service: Service, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """终端客户端（orchterm attach）的 Unix socket 协议：首行 JSON，之后双向原始字节。"""
    loop = asyncio.get_running_loop()
    try:
        line = await asyncio.wait_for(reader.readline(), timeout=5)
        req = json.loads(line.decode())
    except Exception:
        writer.close()
        return
    target = req.get("target") or ""
    term = service.terminals.get(target)
    if term is None or not term.alive:
        writer.write((json.dumps({"ok": False, "error": "终端不存在或已结束"}) + "\n").encode())
        await writer.drain()
        writer.close()
        return
    cols, rows = int(req.get("cols") or 120), int(req.get("rows") or 32)
    term.resize(cols, rows)
    writer.write((json.dumps({"ok": True, "id": term.id, "name": term.name, "cols": cols, "rows": rows}) + "\n").encode())
    buf = term.replay()
    if buf:
        writer.write(buf)
    await writer.drain()

    queue: asyncio.Queue = asyncio.Queue(maxsize=500)

    def on_output(data: bytes) -> None:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, data)
        except RuntimeError:
            pass

    term.subscribe(on_output)

    async def pump_out():
        while True:
            data = await queue.get()
            writer.write(data)
            await writer.drain()

    async def pump_in():
        while True:
            data = await reader.read(8192)
            if not data:
                return
            if data.startswith(b"\x00ORCH:"):
                try:
                    msg = json.loads(data[6:].decode())
                except Exception:
                    continue
                if msg.get("op") == "resize":
                    term.resize(int(msg.get("cols") or cols), int(msg.get("rows") or rows))
            else:
                try:
                    term.write(data)
                except (RuntimeError, OSError):
                    return

    tasks = [asyncio.create_task(pump_out()), asyncio.create_task(pump_in())]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
    finally:
        term.unsubscribe(on_output)
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
