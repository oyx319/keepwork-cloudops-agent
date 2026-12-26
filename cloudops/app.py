import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from cloudops.agent_secrets import variables
from cloudops.agents.engine import stale_sources, sweep
from cloudops.integrations.diagnose import diagnose
from cloudops.integrations.ding import deliver, stream
from cloudops.integrations.execute import execute
from cloudops.providers.loader import load
from cloudops.rsi.knowledge import improve
from cloudops.store import Store
from cloudops.workflows.approval import Approvals


def settings():
    cfg = json.loads(
        Path(os.getenv("CLOUDOPS_CONFIG", "config.example.json")).read_text(encoding="utf8")
    )
    validate(cfg)
    return cfg


def validate(cfg):
    for key in ("monitor", "live_actions", "dingtalk", "publish_pr"):
        if type(cfg.get(key, False)) is not bool:
            raise ValueError("boolean required for " + key)
    if cfg.get("monitor") and not any(a.get("sources") for a in cfg["accounts"].values()):
        raise ValueError("no observations configured")
    if cfg.get("dingtalk") and (
        cfg.get("corp") in (None, "", "replace-me")
        or not any(u["role"] == "admin" for u in cfg["users"].values())
    ):
        raise ValueError("configure tenant and administrator first")
    if cfg.get("live_actions") and not cfg.get("dingtalk"):
        raise ValueError("live actions require verified approval channel")
    for info in cfg["accounts"].values():
        if not info.get("env"):
            raise ValueError("missing account environment")
        for s in info.get("sources", {}).values():
            if type(s.get("every", 300)) is not int or s.get("every", 300) < 15:
                raise ValueError("invalid interval")


def cycle(store, cfg):
    flow = Approvals(store, cfg)
    flow.maintain()
    sweep(store, cfg, load)
    flow.maintain()
    diagnose(store, cfg)
    if cfg.get("dingtalk"):
        deliver(store, cfg)
    if cfg.get("live_actions"):
        with store.tx() as db:
            ids = [r[0] for r in db.execute("SELECT id FROM actions WHERE state='ready'")]
        for aid in ids:
            try:
                flow.dispatch(aid, lambda a, p: execute(cfg, a, p))
            except PermissionError:
                logging.warning("Authorization revoked")
    improve(store, cfg)


async def worker(app):
    while True:
        try:
            await asyncio.to_thread(cycle, app.state.store, app.state.cfg)
            app.state.last = int(time.time())
        except Exception as err:
            logging.error("Cycle incomplete (%s)", type(err).__name__)
        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(app):
    cfg = app.state.cfg = settings()
    variables()  # Fail closed before scheduling work if an installed vault cannot be opened.
    app.state.last = 0
    store = app.state.store = Store(Path(cfg["runtime"]) / "ops.db")
    jobs = []
    if cfg.get("monitor"):
        Approvals(store, cfg).maintain(restart=True)
        if cfg.get("dingtalk"):
            client = stream(store, cfg)
            jobs.append(asyncio.create_task(client.start()))
        jobs.append(asyncio.create_task(worker(app)))
    app.state.jobs = jobs
    try:
        yield
    finally:
        for j in jobs:
            j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)


app = FastAPI(
    title="KeepWork CloudOps", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
)


@app.get("/healthz")
def health():
    cfg = app.state.cfg
    if not cfg.get("monitor"):
        return {"status": "standby", "monitoring": False}
    now = int(time.time())
    gaps = list(stale_sources(app.state.store, cfg, now))
    with app.state.store.tx() as db:
        unsent = db.execute("SELECT COUNT(*) FROM notices WHERE sent=0 AND attempts>0").fetchone()[
            0
        ]
    ok = (
        not gaps
        and not unsent
        and now - app.state.last < 180
        and not any(j.done() for j in app.state.jobs)
    )
    return JSONResponse(
        {
            "status": "ok" if ok else "degraded",
            "monitoring": True,
            "last_cycle": app.state.last,
            "stale_sources": len(gaps),
            "delivery_errors": unsent,
        },
        status_code=200 if ok else 503,
    )
