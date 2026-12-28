"""Loopback UI by default, with a separate TLS-only isolated server profile."""

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from cloudops.app import app, settings
from cloudops.rsi.knowledge import SKILLS, replay, vectors

from . import access, advisor, drafts, identity, lab, learning, proxy, robot, streaming, work

ROOT = Path(__file__).parent
MARKER = Path("runtime/simulate-until")
HOST = access.server_host()
app.state.console_host = HOST
app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=[HOST] if HOST else ["localhost", "127.0.0.1"]
)
app.mount("/ui", StaticFiles(directory=ROOT / "static"), name="ui")

original_lifespan = app.router.lifespan_context


@asynccontextmanager
async def pc_lifespan(application):
    # Verify the PC profile before starting any production background job.
    config = settings()
    if HOST and (
        any(config.get(k) for k in ("monitor", "console_stream", "stream_replies"))
        or config["accounts"]["local-pc"].get("sources")
    ):
        raise ValueError("The HTTPS console must run without event workers and Stream")
    if set(config["accounts"]) != {"local-pc"} or any(
        config.get(k) for k in ("dingtalk", "live_actions", "publish_pr")
    ):
        raise ValueError("PC profile requires isolated local monitoring")
    async with original_lifespan(application):
        work.setup(application.state.store)
        identity.setup(application.state.store)
        application.state.access_lock = asyncio.Lock()
        learning.setup(application.state.store)
        application.state.advisor = advisor.Advisor()
        application.state.robot = robot.Robot(application.state.advisor.profiles.vault)
        task = application.state.console_stream = streaming.subscribe(application)
        try:
            yield
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


app.router.lifespan_context = pc_lifespan
access.attach(app)
work.attach(app)
advisor.attach(app)
lab.attach(app)
streaming.attach(app)
learning.attach(app)
proxy.attach(app)


@app.middleware("http")
async def local_only(request: Request, call_next):
    response = await access.guard(request, call_next)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'; object-src 'none'"
    )
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


def remaining():
    try:
        return max(0, int(MARKER.stat().st_mtime + 52 - time.time() + 0.999))
    except FileNotFoundError:
        return 0


@app.get("/")
def index(request: Request):
    return FileResponse(ROOT / ("index.html" if request.state.user else "login.html"))


@app.get("/local-probe.js")
def local_probe():
    return Response(
        content="" if remaining() else "/* CloudOps local probe */", media_type="text/javascript"
    )


@app.post("/console/drill/{mode}")
def drill(mode: str):
    cfg = app.state.cfg
    if set(cfg["accounts"]) != {"local-pc"} or any(
        cfg.get(name) for name in ("live_actions", "publish_pr", "dingtalk", "console_stream")
    ):
        raise HTTPException(403, "仅限本地模式")
    if mode == "start":
        if not remaining():
            MARKER.touch()
    elif mode == "end":
        MARKER.unlink(missing_ok=True)
    else:
        raise HTTPException(404)
    with app.state.store.tx() as db:
        work.log(db, "启动本机演练" if mode == "start" else "结束本机演练")
    return {"remaining": remaining()}


@app.get("/local-status")
def local_status():
    with app.state.store.tx() as db:
        probe = db.execute(
            "SELECT checked,success,status FROM samples WHERE account='local-pc' AND source='loopback'"
        ).fetchone()
        rows = db.execute("""SELECT id,resource,rule,opened,updated,state,repeats,detail,
          EXISTS(SELECT 1 FROM audit WHERE ref=incidents.id AND event='rsi_review') AS draft
          FROM incidents WHERE account='local-pc' ORDER BY opened DESC LIMIT 50""").fetchall()
        active = db.execute(
            "SELECT COUNT(*) FROM incidents WHERE account='local-pc' AND state='open'"
        ).fetchone()[0]
        drafts = db.execute("SELECT COUNT(*) FROM audit WHERE event='rsi_review'").fetchone()[0]
    return {
        "server": bool(HOST),
        "now": int(time.time()),
        "last": app.state.last,
        "probe": dict(probe) if probe else None,
        "active": active,
        "drafts": drafts,
        "events": [dict(row) for row in rows],
        "remaining": remaining(),
    }


@app.get("/console/knowledge")
def knowledge(request: Request):
    work.require_local(request)
    guides = []
    for rule, description in SKILLS.items():
        guides.append({"rule": rule, "description": description, "content": learning.guide(rule)})
    store = app.state.store
    return {"skills": guides, "drafts": drafts.listing(store, learning.status(store))}


@app.post("/console/replay/{rule}")
def run_replay(rule: str, request: Request):
    work.require_local(request)
    if rule not in SKILLS:
        raise HTTPException(404)
    cases = vectors(rule)
    replay(rule, cases)
    with app.state.store.tx() as db:
        work.log(db, "技能回放通过", ref=rule)
    return {"rule": rule, "passed": len(cases), "at": int(time.time())}
