"""Localhost-only web UI for Mbak Inem (FastAPI + one WebSocket).

Security: bound to 127.0.0.1 only; Host header must be localhost (blocks DNS rebinding); the WebSocket and API
need the per-run token embedded in the page AND a same-origin Origin header, so other websites open in the
browser cannot drive Inem. No external resources are loaded (works offline, nothing leaves the Mac).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import secrets
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from ..config import expand

STATIC = Path(__file__).parent / "static"
_AVATAR_NAME = re.compile(r"^[a-z0-9_@\-]+\.(png|jpg|icns)$")


def _overlays(cfg) -> dict:
    o = getattr(getattr(cfg, "avatar", None), "overlays", None)
    get = lambda k, d: getattr(o, k, d) if o else d
    return {"standby_filter": get("standby_filter", "grayscale(1) brightness(0.85)"),
            "ring_color": get("ring_color", "#c9a227"), "thinking_color": get("thinking_color", "#8e2b3a"),
            "pulse_seconds": get("pulse_seconds", 2.2), "wave_seconds": get("wave_seconds", 2.5)}


def create_app(engine, cfg, port: int, token: str | None = None) -> FastAPI:
    token = token or secrets.token_urlsafe(24)
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}
    gen_dir = expand(getattr(getattr(cfg, "avatar", None), "generated_dir", "assets/avatar/generated"))
    @contextlib.asynccontextmanager
    async def lifespan(_app):
        if engine.loop is None:  # serve() starts it itself; this covers other hosts (tests, menu bar)
            await engine.start()
        yield
        engine.shutdown()  # here, not after serve(): uvicorn re-raises SIGTERM/SIGINT once serving stops

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.token = token

    @app.middleware("http")
    async def localhost_only(request: Request, call_next):
        if request.headers.get("host") not in allowed_hosts:
            return PlainTextResponse("forbidden host", status_code=403)
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; style-src 'self' "
                                                   "'unsafe-inline'; script-src 'self'; connect-src 'self'")
        return resp

    def authorized(request) -> bool:
        origin = request.headers.get("origin")
        return (request.headers.get("x-inem-token") or request.query_params.get("token")) == token and \
            (origin is None or origin in allowed_origins)

    @app.get("/", response_class=HTMLResponse)
    async def index():
        boot = {"token": token, "overlays": _overlays(cfg), "avatar": (gen_dir / "header.png").exists()}
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        return html.replace("__BOOT__", json.dumps(boot).replace("<", "\\u003c"))

    @app.get("/avatar/{name}")
    async def avatar(name: str):
        f = gen_dir / name
        if not _AVATAR_NAME.match(name) or not f.is_file():
            return PlainTextResponse("no avatar", status_code=404)  # UI falls back to the "MI" circle
        return FileResponse(f)

    @app.get("/api/memory")
    async def memory(request: Request, q: str = ""):
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return [m.__dict__ for m in engine.memories(q)]

    @app.get("/api/knowledge")
    async def knowledge(request: Request):
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await asyncio.get_running_loop().run_in_executor(None, engine.knowledge)

    @app.get("/api/graph")
    async def graph(request: Request):
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await asyncio.get_running_loop().run_in_executor(None, engine.graph_json)

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        if sock.query_params.get("token") != token or sock.headers.get("origin") not in allowed_origins \
                or sock.headers.get("host") not in allowed_hosts:
            await sock.close(code=4403)
            return
        await sock.accept()
        q: asyncio.Queue = asyncio.Queue()
        unsub = engine.subscribe(q.put_nowait)
        await sock.send_json({"type": "hello", "state": engine.state(), "log": list(engine.log)})

        async def sender():
            while True:
                await sock.send_json(await q.get())

        send_task = asyncio.create_task(sender())
        try:
            while True:
                await handle_client(engine, sock, await sock.receive_json())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            unsub()
            send_task.cancel()

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


async def handle_client(engine, sock: WebSocket, msg: dict):
    t, v = msg.get("type"), msg.get("value")
    if t == "text":
        await engine.submit(str(msg.get("text", ""))[:4000], "text")
    elif t == "mode" and v in ("voice", "text"):
        await engine.set_input_mode(v)
    elif t == "mute":
        await engine.set_mute(bool(v))
    elif t == "stop":
        engine.stop_speaking()
    elif t == "tts":
        engine.set_tts(bool(v))
    elif t == "standby":
        engine.go_standby()
    elif t == "typing":
        engine.typing = bool(v)
    elif t == "forget":
        ids = msg.get("ids")
        await engine.forget("all" if ids == "all" else [int(i) for i in ids or [] if str(i).isdigit()])
    elif t == "enroll":
        await engine.start_enrollment()
    elif t == "enroll_cancel":
        await engine.cancel_enrollment()
    elif t == "forget_voice":
        await engine.forget_voice()
    elif t == "knowledge":
        data = await asyncio.get_running_loop().run_in_executor(None, engine.knowledge)
        await sock.send_json({"type": "knowledge", **data})
    elif t == "graph":
        data = await asyncio.get_running_loop().run_in_executor(None, engine.graph_json)
        await sock.send_json({"type": "graph", **data})
    elif t == "memories":
        await sock.send_json({"type": "memories", "items": [m.__dict__ for m in engine.memories(str(msg.get("q", "")))]})


def make_server(engine, cfg):
    """uvicorn server bound to 127.0.0.1 only, plus its URL."""
    import uvicorn
    port = int(getattr(getattr(cfg, "web", None), "port", 8765))
    app = create_app(engine, cfg, port)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", ws="auto"))
    return server, f"http://127.0.0.1:{port}/"


async def serve(engine, cfg, open_browser: bool | None = None):
    server, url = make_server(engine, cfg)
    engine.subscribe(lambda ev: print(f"[{ev['type']}] {ev.get('text', '')}") if ev["type"] in ("reply", "user", "warn") else None)
    print(f"Mbak Inem web UI: {url}  (localhost only, Ctrl-C to quit)")
    await engine.start()
    if open_browser if open_browser is not None else getattr(getattr(cfg, "web", None), "open_browser", True):
        import subprocess
        subprocess.Popen(["open", url])
    try:
        await server.serve()
    finally:
        engine.shutdown()  # idempotent; covers startup failures
