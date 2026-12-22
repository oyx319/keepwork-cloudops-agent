"""Loopback-only management UI for the PC Compose profile."""

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from cloudops.app import app, settings
from cloudops.rsi.knowledge import SKILLS, replay, vectors

from . import advisor, learning, streaming, work

ROOT = Path(__file__).parent
MARKER = Path("runtime/simulate-until")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
app.mount("/ui", StaticFiles(directory=ROOT / "static"), name="ui")

original_lifespan = app.router.lifespan_context


@asynccontextmanager
async def pc_lifespan(application):
    # Verify the PC profile before starting any production background job.
    config = settings()
    if set(config["accounts"]) != {"local-pc"} or any(
        config.get(k) for k in ("dingtalk", "live_actions", "publish_pr")
    ):
        raise ValueError("PC profile requires isolated local monitoring")
    async with original_lifespan(application):
        work.setup(application.state.store)
        learning.setup(application.state.store)
        application.state.advisor = advisor.Advisor()
        task = application.state.console_stream = streaming.subscribe(application)
        try:
            yield
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


app.router.lifespan_context = pc_lifespan
work.attach(app)
advisor.attach(app)
streaming.attach(app)
learning.attach(app)


@app.get("/console/accounts")
@app.post("/console/accounts/{name}/{op}")
@app.get("/console/costs")
@app.get("/console/costs/progress")
@app.post("/console/costs/budget")
@app.post("/console/costs/sync")
async def account_proxy(request: Request, name: str = "", op: str = ""):
    if request.headers.get("X-CloudOps") != "local":
        raise HTTPException(403)
    cost = request.url.path in (
        "/console/costs",
        "/console/costs/progress",
        "/console/costs/sync",
        "/console/costs/budget",
    )
    path = request.url.path if cost else "/console/accounts"
    content = None
    if request.method == "POST":
        if not cost and (
            name not in ("xiong1", "xiong2", "volc", "qiniu")
            or op
            not in (
                "save",
                "sync",
                "pause",
                "resume",
                "reload",
            )
        ):
            raise HTTPException(404)
        if (
            request.headers.get("content-type") != "application/json"
            or not request.headers.get("content-length", "").isdigit()
            or int(request.headers["content-length"]) > 2048
        ):
            raise HTTPException(400)
        content = await request.body()
        if not cost:
            path += f"/{name}/{op}"
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=4) as client:
            response = await client.request(
                request.method,
                "http://collector:8091" + path,
                content=content,
                headers={"X-CloudOps": "local", "Content-Type": "application/json"},
            )
    except httpx.HTTPError:
        raise HTTPException(503, "采集服务暂时不可用") from None
    if response.status_code != 200:
        raise HTTPException(response.status_code, "采集配置无效或服务不可用")
    if request.method == "POST":
        op_label = {
            "sync": "请求同步",
            "save": "调整采集范围",
            "pause": "暂停采集",
            "resume": "恢复采集",
            "reload": "重载只读身份",
            "budget": "更新本地预算",
        }
        label = op_label.get(path.split("/")[-1], "更新采集设置")
        with app.state.store.tx() as db:
            work.log(db, label, name if not cost else "")
    return work.decorate(response.json()) if path == "/console/costs" else response.json()


@app.middleware("http")
async def local_only(request: Request, call_next):
    if request.method not in {"GET", "HEAD"}:
        origin = urlsplit(request.headers.get("origin", ""))
        if (
            origin.netloc != request.headers["host"]
            or origin.scheme != "http"
            or request.headers.get("X-CloudOps") != "local"
        ):
            return Response(status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'; object-src 'none'"
    )
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def remaining():
    try:
        return max(0, int(MARKER.stat().st_mtime + 52 - time.time() + 0.999))
    except FileNotFoundError:
        return 0


@app.get("/")
def index():
    return FileResponse(ROOT / "index.html")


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
        "now": int(time.time()),
        "last": app.state.last,
        "probe": dict(probe) if probe else None,
        "active": active,
        "drafts": drafts,
        "events": [dict(row) for row in rows],
        "remaining": remaining(),
    }


@app.get("/console/knowledge")
def knowledge():
    guides = []
    for rule, description in SKILLS.items():
        guides.append({"rule": rule, "description": description, "content": learning.guide(rule)})
    drafts = []
    with app.state.store.tx() as db:
        reviews = db.execute("""SELECT ref,at,rule FROM audit JOIN incidents ON incidents.id=audit.ref
            WHERE event='rsi_review' AND account='local-pc' ORDER BY at DESC LIMIT 50""").fetchall()
    for row in reviews:
        folder = Path("runtime/drafts") / row["ref"]
        rule = row["rule"]
        if rule not in SKILLS:
            continue
        skill = folder / "skills" / rule / "SKILL.md"
        for file in folder.glob("docs/cases/*.md"):
            drafts.append(
                {
                    "id": row["ref"],
                    "at": row["at"],
                    "rule": rule,
                    "skill": skill.read_text(encoding="utf8") if skill.is_file() else "",
                    "text": file.read_text(encoding="utf8"),
                }
            )
    return {"skills": guides, "drafts": drafts}


@app.post("/console/replay/{rule}")
def run_replay(rule: str):
    if rule not in SKILLS:
        raise HTTPException(404)
    cases = vectors(rule)
    replay(rule, cases)
    with app.state.store.tx() as db:
        work.log(db, "技能回放通过", ref=rule)
    return {"rule": rule, "passed": len(cases), "at": int(time.time())}
